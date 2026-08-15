from __future__ import annotations

import hashlib
import json
from functools import partial
from typing import Any
from uuid import UUID

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from pretty_listener_backend.db.models import UsageLedger
from pretty_listener_backend.errors import AppError
from pretty_listener_backend.storage import InMemoryObjectStorage
from pretty_listener_backend.summary import OpenAICompatibleSummaryProvider

from .conftest import headers
from .test_domain_isolation import create_dialog


def test_me_exposes_safe_claims_and_current_usage(client: TestClient) -> None:
    response = client.get(
        "/v1/me",
        headers={
            **headers(),
            "X-Dev-Name": "Alice Example",
            "X-Dev-Email": "alice@example.test",
            "X-Dev-Username": "alice-handle",
        },
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["subject"] == "alice"
    assert body["claims"] == {
        "name": "Alice Example",
        "email": "alice@example.test",
        "preferred_username": "alice-handle",
        "picture": None,
        "email_verified": None,
    }
    assert body["usage"]["audio"]["unit"] == "bytes"
    assert body["usage"]["summary"]["unit"] == "tokens"
    assert body["usage"]["tokens_remaining"] == body["usage"]["summary"]["remaining"]

    standalone = client.get("/v1/me/usage", headers=headers())
    assert standalone.status_code == 200
    assert standalone.json() == body["usage"]


def test_summary_job_accepts_full_transcript_and_is_idempotent(client: TestClient) -> None:
    dialog = create_dialog(client)
    transcript = "Alice: Ship the release Friday.\nBob: I will own the rollout checklist."
    payload = {
        "transcript": transcript,
        "source_utterance_count": 2,
        "language": "en",
    }
    request_headers = {**headers(), "Idempotency-Key": "desktop-summary-1"}

    created = client.post(
        f"/v1/dialogs/{dialog['id']}/summary-jobs",
        headers=request_headers,
        json=payload,
    )
    assert created.status_code == 201, created.text
    summary = created.json()
    assert summary["dialog_id"] == dialog["id"]
    assert summary["source_utterance_count"] == 2
    assert transcript in summary["text"]

    usage_after_first = client.get("/v1/me/usage", headers=headers()).json()
    assert usage_after_first["tokens_used"] > 0

    async def load_ledger() -> UsageLedger:
        async with client.app.state.database.session_factory() as session:
            ledger = await session.scalar(
                select(UsageLedger).where(UsageLedger.dialog_summary_id == UUID(summary["id"]))
            )
            assert ledger is not None
            return ledger

    ledger = client.portal.call(load_ledger)
    assert ledger.operation == "summary"
    assert ledger.input_tokens > 0
    assert ledger.output_tokens > 0
    replayed = client.post(
        f"/v1/dialogs/{dialog['id']}/summary-jobs",
        headers=request_headers,
        json=payload,
    )
    assert replayed.status_code == 200, replayed.text
    assert replayed.headers["Idempotent-Replayed"] == "true"
    assert replayed.json()["id"] == summary["id"]
    assert client.get("/v1/me/usage", headers=headers()).json() == usage_after_first
    listed = client.get(
        f"/v1/dialogs/{dialog['id']}/summaries",
        headers=headers(),
    ).json()
    assert [item["id"] for item in listed] == [summary["id"]]


def test_summary_idempotency_key_cannot_be_reused_for_new_text(client: TestClient) -> None:
    dialog = create_dialog(client)
    url = f"/v1/dialogs/{dialog['id']}/summary-jobs"
    request_headers = {**headers(), "Idempotency-Key": "desktop-summary-conflict"}
    assert (
        client.post(url, headers=request_headers, json={"transcript": "first"}).status_code == 201
    )
    conflict = client.post(url, headers=request_headers, json={"transcript": "second"})
    assert conflict.status_code == 409
    assert conflict.json()["code"] == "IDEMPOTENCY_KEY_REUSED"


def test_summary_idempotency_key_binds_the_complete_request(client: TestClient) -> None:
    dialog = create_dialog(client)
    url = f"/v1/dialogs/{dialog['id']}/summary-jobs"
    request_headers = {**headers(), "Idempotency-Key": "desktop-summary-complete-request"}
    payload = {
        "transcript": "the exact same transcript",
        "language": "en",
        "source_utterance_count": 1,
    }
    assert client.post(url, headers=request_headers, json=payload).status_code == 201

    changed_hint = client.post(
        url,
        headers=request_headers,
        json={**payload, "language": "de"},
    )
    assert changed_hint.status_code == 409
    assert changed_hint.json()["code"] == "IDEMPOTENCY_KEY_REUSED"


def test_summary_quota_error_contains_local_fallback_metadata(client: TestClient) -> None:
    client.app.state.settings.free_monthly_summary_tokens = 100
    dialog = create_dialog(client)
    response = client.post(
        f"/v1/dialogs/{dialog['id']}/summary-jobs",
        headers=headers(),
        json={"transcript": "A transcript that cannot fit into the tiny quota."},
    )
    assert response.status_code == 429
    body = response.json()
    assert body["code"] == "MONTHLY_SUMMARY_TOKEN_QUOTA_EXCEEDED"
    assert body["details"]["resource"] == "summary"
    assert body["details"]["unit"] == "tokens"
    assert body["details"]["remaining"] == 100
    assert body["details"]["fallback"] == "local"
    assert body["details"]["period_end"]


def test_summary_transcript_runtime_limit_is_enforced(client: TestClient) -> None:
    client.app.state.settings.summary_max_transcript_chars = 5
    dialog = create_dialog(client)
    response = client.post(
        f"/v1/dialogs/{dialog['id']}/summary-jobs",
        headers=headers(),
        json={"transcript": "123456"},
    )
    assert response.status_code == 413
    assert response.json()["code"] == "SUMMARY_TRANSCRIPT_TOO_LARGE"


def test_audio_quota_error_uses_the_shared_usage_contract(client: TestClient) -> None:
    client.app.state.settings.free_monthly_audio_bytes = 1
    dialog = create_dialog(client)
    session = client.post(
        "/v1/transcription/sessions",
        headers=headers(),
        json={"dialog_id": dialog["id"], "kind": "live"},
    ).json()
    prepared = client.post(
        f"/v1/transcription/sessions/{session['id']}/chunks:prepare",
        headers=headers(),
        json={
            "sequence_no": 0,
            "source": "self",
            "audio_started_at": "2026-08-12T12:00:00Z",
            "audio_ended_at": "2026-08-12T12:00:01Z",
            "codec": "wav",
            "content_type": "audio/wav",
            "sample_rate": 16000,
            "expected_size_bytes": 2,
        },
    ).json()
    storage = client.app.state.object_storage
    assert isinstance(storage, InMemoryObjectStorage)
    object_key = next(key for key in storage.object_metadata if prepared["chunk"]["id"] in key)
    audio = b"ab"
    client.portal.call(partial(storage.put, object_key, audio, content_type="audio/wav"))
    rejected = client.post(
        f"/v1/transcription/sessions/{session['id']}/chunks/"
        f"{prepared['chunk']['id']}:complete-upload",
        headers=headers(),
        json={"sha256": hashlib.sha256(audio).hexdigest(), "size_bytes": len(audio)},
    )
    assert rejected.status_code == 429
    body = rejected.json()
    assert body["code"] == "MONTHLY_AUDIO_QUOTA_EXCEEDED"
    assert body["details"]["resource"] == "audio"
    assert body["details"]["remaining"] == 1
    assert body["details"]["fallback"] == "local"


@pytest.mark.asyncio
async def test_openai_compatible_summary_sends_the_full_transcript() -> None:
    transcript = "Speaker 1: exact first line\nSpeaker 2: exact final line"
    captured: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["authorization"] = request.headers.get("Authorization")
        captured["body"] = json.loads(request.content)
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": "Decision: ship Friday."}}],
                "usage": {"prompt_tokens": 31, "completion_tokens": 7},
            },
        )

    provider = OpenAICompatibleSummaryProvider(
        "https://summary.example/v1",
        "summary-model",
        "secret-value",
        timeout_seconds=10,
        max_output_tokens=512,
        transport=httpx.MockTransport(handler),
    )
    result = await provider.summarize(transcript, language="en")
    assert captured["authorization"] == "Bearer secret-value"
    assert captured["body"]["messages"][1] == {"role": "user", "content": transcript}
    assert captured["body"]["max_tokens"] == 512
    assert result.text == "Decision: ship Friday."
    assert (result.input_tokens, result.output_tokens) == (31, 7)


@pytest.mark.asyncio
async def test_openai_compatible_summary_maps_transport_failure_to_fallback_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("offline", request=request)

    provider = OpenAICompatibleSummaryProvider(
        "https://summary.example/v1",
        "summary-model",
        None,
        timeout_seconds=10,
        max_output_tokens=512,
        transport=httpx.MockTransport(handler),
    )
    with pytest.raises(AppError) as error:
        await provider.summarize("full transcript")
    assert error.value.code == "SUMMARY_PROVIDER_UNAVAILABLE"
    assert error.value.status_code == 503
    assert error.value.details["fallback"] == "local"


@pytest.mark.asyncio
async def test_openai_compatible_summary_healthchecks_the_configured_model() -> None:
    def healthy(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/models"
        assert request.headers["Authorization"] == "Bearer secret-value"
        return httpx.Response(200, json={"data": [{"id": "summary-model"}]})

    provider = OpenAICompatibleSummaryProvider(
        "https://summary.example/v1",
        "summary-model",
        "secret-value",
        timeout_seconds=10,
        max_output_tokens=512,
        transport=httpx.MockTransport(healthy),
    )
    await provider.healthcheck()

    def missing(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": [{"id": "another-model"}]})

    unavailable = OpenAICompatibleSummaryProvider(
        "https://summary.example/v1",
        "summary-model",
        "secret-value",
        timeout_seconds=10,
        max_output_tokens=512,
        transport=httpx.MockTransport(missing),
    )
    with pytest.raises(ValueError, match="absent"):
        await unavailable.healthcheck()
