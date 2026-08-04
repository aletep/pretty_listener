from __future__ import annotations

import asyncio
import hashlib
import json
from collections.abc import Sequence
from functools import partial
from typing import Any

from fastapi.testclient import TestClient

from pretty_listener_backend.events.bus import InMemoryEventBus
from pretty_listener_backend.providers import MockSttProvider, ProviderCandidate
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
    assert object_key not in client.app.state.object_storage.objects
    status = client.get(f"/v1/transcription/sessions/{session_id}", headers=headers()).json()
    assert status["state"] == "completed"
    assert status["completed_chunks"] == 1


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


def test_websocket_reconnect_replays_durable_events(client: TestClient) -> None:
    session_id = create_session(client)
    with client.websocket_connect("/v1/events", headers=headers()) as websocket:
        created = websocket.receive_json()
        assert created["event_type"] == "transcription.session.created"
        cursor = created["cursor"]

    prepare_and_upload(client, session_id, 0, b"TEXT:reconnect")
    with client.websocket_connect(f"/v1/events?cursor={cursor}", headers=headers()) as websocket:
        queued = websocket.receive_json()
        assert queued["event_type"] == "transcription.chunk.queued"
        assert queued["payload"]["session_id"] == session_id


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
