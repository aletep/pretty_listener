from __future__ import annotations

import asyncio
import hashlib
import json
from collections.abc import Sequence
from functools import partial
from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from pretty_listener_backend.cleanup import CleanupWorker
from pretty_listener_backend.db.models import ProviderConfig
from pretty_listener_backend.errors import AppError
from pretty_listener_backend.events.bus import InMemoryEventBus
from pretty_listener_backend.providers import MockSttProvider, ProviderCandidate, ProviderResult
from pretty_listener_backend.providers.router import ProviderRegistry
from pretty_listener_backend.storage import InMemoryObjectStorage
from pretty_listener_backend.transcription.worker import TranscriptionWorker

from .conftest import headers
from .test_domain_isolation import create_dialog


class StaticRouter:
    def __init__(self, candidates: Sequence[ProviderCandidate]) -> None:
        self._candidates = list(candidates)

    async def candidates(self, *_args: Any, **_kwargs: Any) -> list[ProviderCandidate]:
        return self._candidates


def create_session(client: TestClient) -> str:
    dialog = create_dialog(client)
    response = client.post(
        "/v1/transcription/sessions",
        headers=headers(),
        json={"dialog_id": dialog["id"], "kind": "live", "language": "en"},
    )
    assert response.status_code == 201, response.text
    return response.json()["id"]


def prepare_and_upload(
    client: TestClient,
    session_id: str,
    sequence_no: int,
    audio: bytes,
    *,
    started_at: str = "2026-08-04T12:00:00Z",
) -> tuple[str, dict[str, Any], str]:
    prepared = client.post(
        f"/v1/transcription/sessions/{session_id}/chunks:prepare",
        headers=headers(),
        json={
            "sequence_no": sequence_no,
            "source": "self",
            "audio_started_at": started_at,
            "audio_ended_at": "2026-08-04T12:00:01Z",
            "codec": "wav",
            "content_type": "audio/wav",
            "sample_rate": 16000,
            "channels": 1,
            "expected_size_bytes": len(audio),
        },
    )
    assert prepared.status_code == 201, prepared.text
    body = prepared.json()
    assert body["upload_url"].startswith("memory://")
    chunk_id = body["chunk"]["id"]
    storage = client.app.state.object_storage
    assert isinstance(storage, InMemoryObjectStorage)
    object_key = next(key for key in storage.object_metadata if chunk_id in key)
    client.portal.call(partial(storage.put, object_key, audio, content_type="audio/wav"))
    completed = client.post(
        f"/v1/transcription/sessions/{session_id}/chunks/{chunk_id}:complete-upload",
        headers=headers(),
        json={"sha256": hashlib.sha256(audio).hexdigest(), "size_bytes": len(audio)},
    )
    assert completed.status_code == 202, completed.text
    event_bus = client.app.state.event_bus
    assert isinstance(event_bus, InMemoryEventBus)
    event = event_bus.messages[-1]
    assert event.key == session_id
    assert event.value["payload"]["object_key"] == object_key
    assert audio.decode("utf-8", errors="ignore") not in json.dumps(event.value)
    return chunk_id, event.value, object_key


def worker(client: TestClient, router: Any | None = None) -> TranscriptionWorker:
    return TranscriptionWorker(
        client.app.state.database.session_factory,
        client.app.state.settings,
        client.app.state.object_storage,
        router=router,
    )


def test_provider_registry_reloads_updated_configuration(client: TestClient) -> None:
    registry = ProviderRegistry(client.app.state.settings)
    config = ProviderConfig(
        id=uuid4(),
        name="first-name",
        adapter="mock",
        server_version=1,
    )

    first = registry.get(config)
    config.name = "rotated-name"
    config.server_version += 1
    second = registry.get(config)

    assert first is not second
    assert isinstance(second, MockSttProvider)
    assert second.name == "rotated-name"


def test_provider_registry_rejects_legacy_insecure_config_in_production(
    client: TestClient,
) -> None:
    client.app.state.settings.environment = "production"
    registry = ProviderRegistry(client.app.state.settings)
    config = ProviderConfig(
        id=uuid4(),
        name="legacy-mock",
        adapter="mock",
        server_version=1,
    )

    with pytest.raises(AppError, match="Mock transcription providers"):
        registry.get(config)


@pytest.mark.parametrize(
    "endpoint",
    [
        "https://operator:must-not-leak@stt.example/v1",
        "https://stt.example/v1?api_key=must-not-leak",
    ],
)
def test_provider_registry_rejects_legacy_credential_bearing_endpoint_in_production(
    client: TestClient,
    endpoint: str,
) -> None:
    client.app.state.settings.environment = "production"
    registry = ProviderRegistry(client.app.state.settings)
    config = ProviderConfig(
        id=uuid4(),
        name="legacy-credential-bearing-provider",
        adapter="openai_compatible",
        endpoint=endpoint,
        model="whisper",
        secret_namespace="pretty-listener-app",
        secret_name="stt-provider",
        secret_key="api-key",
        server_version=1,
    )

    with pytest.raises(AppError, match="credential-free HTTPS base URLs") as raised:
        registry.get(config)
    assert "must-not-leak" not in str(raised.value)


def test_presigned_upload_to_idempotent_mock_result(client: TestClient) -> None:
    session_id = create_session(client)
    _chunk_id, event, object_key = prepare_and_upload(
        client, session_id, 0, b"TEXT:hello from mock"
    )
    finish = client.post(f"/v1/transcription/sessions/{session_id}:finish", headers=headers())
    assert finish.status_code == 200
    transcription_worker = worker(client)
    first = client.portal.call(transcription_worker.process, event)
    second = client.portal.call(transcription_worker.process, event)
    assert first.state == "completed"
    assert second.duplicate is True
    results = client.get(
        f"/v1/transcription/sessions/{session_id}/results", headers=headers()
    ).json()["items"]
    assert [item["text"] for item in results] == ["hello from mock"]
    cleanup = CleanupWorker(
        client.app.state.database.session_factory,
        client.app.state.settings,
        client.app.state.object_storage,
    )
    cleanup_outcome = client.portal.call(cleanup.process_one)
    assert cleanup_outcome is not None
    assert cleanup_outcome.state == "completed"
    assert object_key not in client.app.state.object_storage.objects
    status = client.get(f"/v1/transcription/sessions/{session_id}", headers=headers()).json()
    assert status["state"] == "completed"
    assert status["completed_chunks"] == 1


def test_chunk_prepare_replay_requires_identical_metadata_and_prepared_state(
    client: TestClient,
) -> None:
    session_id = create_session(client)
    payload = {
        "sequence_no": 0,
        "source": "self",
        "device_name": "review-microphone",
        "audio_started_at": "2026-08-04T12:00:00Z",
        "audio_ended_at": "2026-08-04T12:00:01Z",
        "local_cluster_id": 7,
        "codec": "wav",
        "content_type": "audio/wav",
        "sample_rate": 16_000,
        "channels": 1,
        "expected_size_bytes": 2,
    }
    url = f"/v1/transcription/sessions/{session_id}/chunks:prepare"

    prepared = client.post(url, headers=headers(), json=payload)
    assert prepared.status_code == 201, prepared.text
    chunk_id = prepared.json()["chunk"]["id"]

    identical_replay = client.post(url, headers=headers(), json=payload)
    assert identical_replay.status_code == 201, identical_replay.text
    assert identical_replay.json()["chunk"]["id"] == chunk_id

    changed = client.post(
        url,
        headers=headers(),
        json={**payload, "source": "remote", "sample_rate": 48_000},
    )
    assert changed.status_code == 409
    assert changed.json()["code"] == "CHUNK_PREPARE_MISMATCH"
    assert changed.json()["details"]["mismatched_fields"] == [
        "source",
        "sample_rate",
    ]

    storage = client.app.state.object_storage
    assert isinstance(storage, InMemoryObjectStorage)
    object_key = next(key for key in storage.object_metadata if chunk_id in key)
    client.portal.call(partial(storage.put, object_key, b"ab", content_type="audio/wav"))
    completed = client.post(
        f"/v1/transcription/sessions/{session_id}/chunks/{chunk_id}:complete-upload",
        headers=headers(),
        json={"sha256": hashlib.sha256(b"ab").hexdigest(), "size_bytes": 2},
    )
    assert completed.status_code == 202, completed.text

    completed_replay = client.post(url, headers=headers(), json=payload)
    assert completed_replay.status_code == 409
    assert completed_replay.json()["code"] == "CHUNK_UPLOAD_ALREADY_COMPLETED"


def test_out_of_order_workers_return_ordered_results(client: TestClient) -> None:
    session_id = create_session(client)
    _, first_event, _ = prepare_and_upload(client, session_id, 0, b"TEXT:first")
    _, second_event, _ = prepare_and_upload(client, session_id, 1, b"TEXT:second")
    client.post(f"/v1/transcription/sessions/{session_id}:finish", headers=headers())
    provider = MockSttProvider(delay_by_sequence={0: 0.08, 1: 0.0})
    candidate = ProviderCandidate(
        config_id=None,
        name="delayed-mock",
        model="test",
        provider=provider,
        timeout_seconds=2,
        max_attempts=1,
        priority=1,
        weight=1,
    )
    transcription_worker = worker(client, StaticRouter([candidate]))

    async def process_out_of_order() -> None:
        await asyncio.gather(
            transcription_worker.process(first_event),
            transcription_worker.process(second_event),
        )

    client.portal.call(process_out_of_order)
    results = client.get(
        f"/v1/transcription/sessions/{session_id}/results", headers=headers()
    ).json()["items"]
    assert [item["text"] for item in results] == ["first", "second"]
    assert [item["sequence_no"] for item in results] == [0, 1]


def test_worker_retry_and_fallback(client: TestClient) -> None:
    session_id = create_session(client)
    _, event, _ = prepare_and_upload(client, session_id, 7, b"TEXT:fallback worked")
    client.post(f"/v1/transcription/sessions/{session_id}:finish", headers=headers())
    failing = MockSttProvider(fail_attempts_by_sequence={7: 99}, name="failing")
    healthy = MockSttProvider(name="healthy")
    candidates = [
        ProviderCandidate(None, "failing", "a", failing, 2, 1, 1, 1),
        ProviderCandidate(None, "healthy", "b", healthy, 2, 1, 2, 1),
    ]
    outcome = client.portal.call(worker(client, StaticRouter(candidates)).process, event)
    assert outcome.state == "completed"
    assert failing.attempts[7] == 1
    assert healthy.attempts[7] == 1
    result = client.get(
        f"/v1/transcription/sessions/{session_id}/results", headers=headers()
    ).json()["items"]
    assert result[0]["text"] == "fallback worked"


def test_invalid_provider_result_marks_chunk_failed_instead_of_stranding_it(
    client: TestClient,
) -> None:
    class OversizedResultProvider(MockSttProvider):
        async def transcribe(self, _request: Any) -> ProviderResult:
            return ProviderResult(text="x" * 200_001, language="en")

    session_id = create_session(client)
    _, event, _ = prepare_and_upload(client, session_id, 0, b"provider payload")
    client.post(f"/v1/transcription/sessions/{session_id}:finish", headers=headers())
    candidate = ProviderCandidate(
        None,
        "oversized-result",
        "test",
        OversizedResultProvider(),
        2,
        1,
        1,
        1,
    )

    outcome = client.portal.call(worker(client, StaticRouter([candidate])).process, event)

    assert outcome.state == "failed"
    status = client.get(f"/v1/transcription/sessions/{session_id}", headers=headers()).json()
    assert status["state"] == "failed"
    assert status["pending_chunks"] == 0


def test_websocket_reconnect_replays_durable_events(client: TestClient) -> None:
    session_id = create_session(client)
    with client.websocket_connect("/v1/events", headers=headers()) as websocket:
        while True:
            created = websocket.receive_json()
            if created["event_type"] == "transcription.session.created":
                break
        cursor = created["cursor"]

    prepare_and_upload(client, session_id, 0, b"TEXT:reconnect")
    with client.websocket_connect(f"/v1/events?cursor={cursor}", headers=headers()) as websocket:
        while True:
            queued = websocket.receive_json()
            if queued["event_type"] == "transcription.chunk.queued":
                break
        assert queued["payload"]["session_id"] == session_id


def test_concurrent_delivery_is_claimed_once(client: TestClient) -> None:
    session_id = create_session(client)
    _, event, _ = prepare_and_upload(client, session_id, 0, b"TEXT:claimed once")
    client.post(f"/v1/transcription/sessions/{session_id}:finish", headers=headers())
    candidate = ProviderCandidate(
        None,
        "slow-mock",
        "test",
        MockSttProvider(delay_by_sequence={0: 0.1}),
        2,
        1,
        1,
        1,
    )
    transcription_worker = worker(client, StaticRouter([candidate]))

    async def deliver_twice() -> list[Any]:
        return list(
            await asyncio.gather(
                transcription_worker.process(event),
                transcription_worker.process(event),
            )
        )

    outcomes = client.portal.call(deliver_twice)
    assert sorted(outcome.duplicate for outcome in outcomes) == [False, True]
    results = client.get(
        f"/v1/transcription/sessions/{session_id}/results", headers=headers()
    ).json()["items"]
    assert [item["text"] for item in results] == ["claimed once"]


def test_cleanup_failure_remains_retryable(client: TestClient) -> None:
    session_id = create_session(client)
    _, event, object_key = prepare_and_upload(client, session_id, 0, b"TEXT:cleanup")
    client.post(f"/v1/transcription/sessions/{session_id}:finish", headers=headers())
    client.portal.call(worker(client).process, event)
    delegate = client.app.state.object_storage

    class FailOnceStorage:
        def __init__(self) -> None:
            self.failed = False

        async def delete(self, key: str) -> None:
            if not self.failed:
                self.failed = True
                raise RuntimeError("temporary object-store failure")
            await delegate.delete(key)

    client.app.state.settings.cleanup_max_backoff_seconds = 0
    cleanup = CleanupWorker(
        client.app.state.database.session_factory,
        client.app.state.settings,
        FailOnceStorage(),
    )
    first = client.portal.call(cleanup.process_one)
    second = client.portal.call(cleanup.process_one)
    assert first is not None and first.state == "pending"
    assert second is not None and second.state == "completed"
    assert object_key not in delegate.objects


def test_admin_retry_requests_reupload_after_cleanup(client: TestClient) -> None:
    session_id = create_session(client)
    chunk_id, event, _ = prepare_and_upload(client, session_id, 0, b"TEXT:retry")
    client.post(f"/v1/transcription/sessions/{session_id}:finish", headers=headers())
    failing = ProviderCandidate(
        None,
        "always-fails",
        "test",
        MockSttProvider(fail_attempts_by_sequence={0: 99}),
        2,
        1,
        1,
        1,
    )
    outcome = client.portal.call(worker(client, StaticRouter([failing])).process, event)
    assert outcome.state == "failed"
    cleanup = CleanupWorker(
        client.app.state.database.session_factory,
        client.app.state.settings,
        client.app.state.object_storage,
    )
    client.portal.call(cleanup.process_one)

    retried = client.post(
        f"/v1/admin/jobs/{session_id}:retry",
        headers=headers("admin", "platform_admin"),
        json={"chunk_ids": [chunk_id]},
    )
    assert retried.status_code == 200, retried.text
    assert retried.json()["queued_chunk_ids"] == []
    assert retried.json()["reupload_required_chunk_ids"] == [chunk_id]
    assert retried.json()["job"]["state"] == "accepting"

    prepared = client.post(
        f"/v1/transcription/sessions/{session_id}/chunks/{chunk_id}:prepare-retry-upload",
        headers=headers(),
    )
    assert prepared.status_code == 200, prepared.text
    assert prepared.json()["chunk"]["generation"] == 2
    assert "/g2.wav" in next(
        key for key in client.app.state.object_storage.object_metadata if "/g2.wav" in key
    )


def test_upload_hash_mismatch_is_rejected(client: TestClient) -> None:
    session_id = create_session(client)
    prepared = client.post(
        f"/v1/transcription/sessions/{session_id}/chunks:prepare",
        headers=headers(),
        json={
            "sequence_no": 0,
            "source": "self",
            "audio_started_at": "2026-08-04T12:00:00Z",
            "audio_ended_at": "2026-08-04T12:00:01Z",
            "codec": "wav",
            "content_type": "audio/wav",
            "sample_rate": 16000,
        },
    ).json()
    chunk_id = prepared["chunk"]["id"]
    storage = client.app.state.object_storage
    object_key = next(key for key in storage.object_metadata if chunk_id in key)
    client.portal.call(partial(storage.put, object_key, b"actual", content_type="audio/wav"))
    response = client.post(
        f"/v1/transcription/sessions/{session_id}/chunks/{chunk_id}:complete-upload",
        headers=headers(),
        json={"sha256": hashlib.sha256(b"other").hexdigest(), "size_bytes": 6},
    )
    assert response.status_code == 409
    assert response.json()["code"] == "AUDIO_HASH_MISMATCH"


def test_finish_queues_unconfirmed_upload_for_cleanup(client: TestClient) -> None:
    session_id = create_session(client)
    prepared = client.post(
        f"/v1/transcription/sessions/{session_id}/chunks:prepare",
        headers=headers(),
        json={
            "sequence_no": 0,
            "source": "self",
            "audio_started_at": "2026-08-04T12:00:00Z",
            "audio_ended_at": "2026-08-04T12:00:01Z",
            "codec": "wav",
            "content_type": "audio/wav",
            "sample_rate": 16000,
        },
    ).json()
    chunk_id = prepared["chunk"]["id"]
    storage = client.app.state.object_storage
    object_key = next(key for key in storage.object_metadata if chunk_id in key)
    client.portal.call(partial(storage.put, object_key, b"orphan", content_type="audio/wav"))

    finished = client.post(f"/v1/transcription/sessions/{session_id}:finish", headers=headers())
    assert finished.status_code == 200
    assert finished.json()["state"] == "completed"
    assert finished.json()["accepted_chunks"] == 0
    cleanup = CleanupWorker(
        client.app.state.database.session_factory,
        client.app.state.settings,
        storage,
    )
    assert client.portal.call(cleanup.process_one).state == "completed"
    assert object_key not in storage.objects
