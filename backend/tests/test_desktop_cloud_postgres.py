from __future__ import annotations

import asyncio
import base64
import hashlib
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from pathlib import Path
from typing import Any, cast
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from pretty_listener_backend.main import create_app
from pretty_listener_backend.settings import AppSettings
from pretty_listener_backend.storage import InMemoryObjectStorage, ObjectMetadata
from pretty_listener_backend.summary import SummaryProviderResult

from .conftest import headers
from .test_domain_isolation import create_dialog

BACKEND_ROOT = Path(__file__).resolve().parents[1]


class CountingSummaryProvider:
    def __init__(self, *, input_tokens: int = 1, output_tokens: int = 1) -> None:
        self.calls = 0
        self.input_tokens = input_tokens
        self.output_tokens = output_tokens

    async def summarize(
        self,
        transcript: str,
        *,
        language: str | None = None,
    ) -> SummaryProviderResult:
        del transcript, language
        self.calls += 1
        # Keep the first transaction open long enough for the concurrent request
        # to contend on the PostgreSQL account-row lock.
        await asyncio.sleep(0.15)
        return SummaryProviderResult(
            text="Concurrent summary",
            provider_name="counting-test",
            model="counting-test",
            input_tokens=self.input_tokens,
            output_tokens=self.output_tokens,
        )


def postgres_client(
    *,
    summary_tokens: int = 250_000,
    max_output_tokens: int = 2_048,
    audio_bytes: int = 2 * 1024 * 1024 * 1024,
) -> TestClient:
    database_url = os.environ.get("TEST_DATABASE_URL")
    if not database_url:
        pytest.skip("Set TEST_DATABASE_URL for PostgreSQL concurrency tests")
    environment = os.environ.copy()
    environment["DATABASE_URL"] = database_url
    subprocess.run(
        [
            sys.executable,
            "-m",
            "alembic",
            "-c",
            str(BACKEND_ROOT / "alembic.ini"),
            "upgrade",
            "head",
        ],
        cwd=BACKEND_ROOT,
        env=environment,
        check=True,
        capture_output=True,
        text=True,
    )
    settings = AppSettings(
        environment="test",
        auth_mode="development",
        database_url=database_url,
        auto_create_schema=False,
        object_storage_backend="memory",
        event_bus_backend="memory",
        redis_enabled=False,
        voiceprint_master_key=base64.b64encode(b"v" * 32).decode(),
        cursor_signing_key="postgres-concurrency-test",
        verify_uploaded_objects=True,
        trusted_hosts=["testserver"],
        log_level="WARNING",
        free_monthly_summary_tokens=summary_tokens,
        summary_max_output_tokens=max_output_tokens,
        free_monthly_audio_bytes=audio_bytes,
    )
    return TestClient(create_app(settings))


@pytest.mark.integration
def test_concurrent_first_requests_reuse_one_user_profile() -> None:
    with postgres_client() as client:
        user = f"first-request-{uuid4()}"

        def load_profile(_index: int) -> Any:
            return client.get("/v1/me", headers=headers(user))

        with ThreadPoolExecutor(max_workers=8) as pool:
            responses = list(pool.map(load_profile, range(8)))

        assert {response.status_code for response in responses} == {200}
        assert len({response.json()["id"] for response in responses}) == 1


@pytest.mark.integration
def test_concurrent_idempotent_summary_invokes_provider_once() -> None:
    with postgres_client() as client:
        provider = CountingSummaryProvider()
        cast(FastAPI, client.app).state.summary_provider = provider
        user = f"idempotency-{uuid4()}"
        dialog = create_dialog(client, user)
        request_headers = {
            **headers(user),
            "Idempotency-Key": "concurrent-identical-request",
        }
        url = f"/v1/dialogs/{dialog['id']}/summary-jobs"

        def submit() -> Any:
            return client.post(
                url,
                headers=request_headers,
                json={"transcript": "the same complete transcript"},
            )

        with ThreadPoolExecutor(max_workers=2) as pool:
            responses = list(pool.map(lambda _index: submit(), range(2)))

        assert sorted(response.status_code for response in responses) == [200, 201]
        assert len({response.json()["id"] for response in responses}) == 1
        assert provider.calls == 1


@pytest.mark.integration
def test_concurrent_summary_requests_cannot_overrun_quota() -> None:
    # A one-character transcript reserves 1 + 100 + 256 = 357 tokens. The
    # provider reports 350 actual tokens, leaving too little capacity for a
    # second request once the first transaction commits.
    with postgres_client(summary_tokens=357, max_output_tokens=100) as client:
        provider = CountingSummaryProvider(input_tokens=175, output_tokens=175)
        cast(FastAPI, client.app).state.summary_provider = provider
        user = f"quota-{uuid4()}"
        dialog = create_dialog(client, user)
        url = f"/v1/dialogs/{dialog['id']}/summary-jobs"

        def submit(index: int) -> Any:
            return client.post(
                url,
                headers={**headers(user), "Idempotency-Key": f"quota-request-{index}"},
                json={"transcript": "a"},
            )

        with ThreadPoolExecutor(max_workers=2) as pool:
            responses = list(pool.map(submit, range(2)))

        assert sorted(response.status_code for response in responses) == [201, 429]
        rejected = next(response for response in responses if response.status_code == 429)
        assert rejected.json()["code"] == "MONTHLY_SUMMARY_TOKEN_QUOTA_EXCEEDED"
        assert provider.calls == 1
        usage = client.get("/v1/me/usage", headers=headers(user)).json()
        assert usage["tokens_used"] == 350


@pytest.mark.integration
def test_concurrent_audio_confirmations_cannot_overrun_quota() -> None:
    with postgres_client(audio_bytes=3) as client:
        user = f"audio-quota-{uuid4()}"
        request_headers = headers(user)
        dialog = create_dialog(client, user)
        storage = cast(InMemoryObjectStorage, cast(FastAPI, client.app).state.object_storage)
        portal = client.portal
        assert portal is not None
        chunks: list[tuple[str, str]] = []
        for _index in range(2):
            session = client.post(
                "/v1/transcription/sessions",
                headers=request_headers,
                json={"dialog_id": dialog["id"], "kind": "live"},
            ).json()
            prepared = client.post(
                f"/v1/transcription/sessions/{session['id']}/chunks:prepare",
                headers=request_headers,
                json={
                    "sequence_no": 0,
                    "source": "self",
                    "audio_started_at": "2026-08-12T12:00:00Z",
                    "audio_ended_at": "2026-08-12T12:00:01Z",
                    "codec": "wav",
                    "content_type": "audio/wav",
                    "sample_rate": 16_000,
                    "expected_size_bytes": 2,
                },
            ).json()
            chunk_id = prepared["chunk"]["id"]
            object_key = next(key for key in storage.object_metadata if chunk_id in key)
            portal.call(partial(storage.put, object_key, b"ab", content_type="audio/wav"))
            chunks.append((session["id"], chunk_id))

        original_head = storage.head
        both_at_storage = asyncio.Event()
        arrivals = 0

        async def coordinated_head(key: str) -> ObjectMetadata:
            nonlocal arrivals
            metadata = await original_head(key)
            arrivals += 1
            if arrivals == 2:
                both_at_storage.set()
            await asyncio.wait_for(both_at_storage.wait(), timeout=5)
            return metadata

        storage.head = coordinated_head  # type: ignore[method-assign]

        def confirm(item: tuple[str, str]) -> Any:
            session_id, chunk_id = item
            return client.post(
                f"/v1/transcription/sessions/{session_id}/chunks/{chunk_id}:complete-upload",
                headers=request_headers,
                json={
                    "sha256": hashlib.sha256(b"ab").hexdigest(),
                    "size_bytes": 2,
                },
            )

        with ThreadPoolExecutor(max_workers=2) as pool:
            responses = list(pool.map(confirm, chunks))

        assert sorted(response.status_code for response in responses) == [202, 429]
        rejected = next(response for response in responses if response.status_code == 429)
        assert rejected.json()["code"] == "MONTHLY_AUDIO_QUOTA_EXCEEDED"
        usage = client.get("/v1/me/usage", headers=request_headers).json()
        assert usage["audio"]["used"] == 2
