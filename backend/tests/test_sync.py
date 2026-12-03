from __future__ import annotations

from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient

from .conftest import headers


def register_device(client: TestClient, installation_id: str) -> str:
    response = client.post(
        "/v1/devices",
        headers=headers(),
        json={
            "installation_id": installation_id,
            "name": installation_id,
            "platform": "linux",
            "app_version": "0.1.0",
        },
    )
    assert response.status_code == 201, response.text
    return response.json()["id"]


def test_duplicate_sync_operation_and_conflict(client: TestClient) -> None:
    device_id = register_device(client, "desktop-a")
    entity_id = str(uuid4())
    operation_id = str(uuid4())
    operation = {
        "operation_id": operation_id,
        "entity_type": "dialog",
        "entity_id": entity_id,
        "operation": "create",
        "payload": {
            "title": "Offline dialog",
            "started_at": "2026-08-04T12:00:00Z",
        },
    }
    first = client.post(
        "/v1/sync/push",
        headers=headers(),
        json={"device_id": device_id, "operations": [operation]},
    )
    assert first.status_code == 200, first.text
    assert first.json()["results"][0]["status"] == "applied"

    duplicate = client.post(
        "/v1/sync/push",
        headers=headers(),
        json={"device_id": device_id, "operations": [operation]},
    )
    assert duplicate.json()["results"][0]["status"] == "duplicate"
    assert duplicate.json()["results"][0]["entity"] == first.json()["results"][0]["entity"]

    stale = {
        "operation_id": str(uuid4()),
        "entity_type": "dialog",
        "entity_id": entity_id,
        "operation": "update",
        "base_version": 99,
        "payload": {"title": "Stale title"},
    }
    conflict = client.post(
        "/v1/sync/push",
        headers=headers(),
        json={"device_id": device_id, "operations": [stale]},
    ).json()["results"][0]
    assert conflict["status"] == "conflict"
    assert conflict["error"]["code"] == "SYNC_VERSION_CONFLICT"
    assert conflict["error"]["details"]["current"]["title"] == "Offline dialog"


def test_two_device_bootstrap_and_tombstone(client: TestClient) -> None:
    device_a = register_device(client, "desktop-a")
    device_b = register_device(client, "desktop-b")
    dialog_id = str(uuid4())
    create = {
        "operation_id": str(uuid4()),
        "entity_type": "dialog",
        "entity_id": dialog_id,
        "operation": "create",
        "payload": {"title": "Shared", "started_at": "2026-08-04T12:00:00Z"},
    }
    assert (
        client.post(
            "/v1/sync/bootstrap/push",
            headers=headers(),
            json={"device_id": device_a, "operations": [create]},
        ).status_code
        == 200
    )

    manifest = client.post(
        "/v1/sync/bootstrap/manifest",
        headers=headers(),
        json={"device_id": device_b, "entities": []},
    )
    assert dialog_id in {item["entity_id"] for item in manifest.json()["download_required"]}
    pull = client.get("/v1/sync/bootstrap/pull", headers=headers()).json()
    assert any(item["entity_id"] == dialog_id for item in pull["items"])

    delete_operation = {
        "operation_id": str(uuid4()),
        "entity_type": "dialog",
        "entity_id": dialog_id,
        "operation": "delete",
        "base_version": 1,
        "payload": {},
    }
    deletion = client.post(
        "/v1/sync/push",
        headers=headers(),
        json={"device_id": device_a, "operations": [delete_operation]},
    ).json()
    cursor = deletion["cursor"]
    changes = client.get("/v1/sync/changes", headers=headers(), params={"cursor": cursor}).json()
    assert changes["changes"] == []
    full = client.get("/v1/sync/changes", headers=headers()).json()
    tombstones = [
        item
        for item in full["changes"]
        if item["entity_id"] == dialog_id and item["operation"] == "delete"
    ]
    assert len(tombstones) == 1


def test_malformed_entity_payload_is_rejected_per_operation(client: TestClient) -> None:
    device_id = register_device(client, "malformed-payload")
    response = client.post(
        "/v1/sync/push",
        headers=headers(),
        json={
            "device_id": device_id,
            "operations": [
                {
                    "operation_id": str(uuid4()),
                    "entity_type": "utterance",
                    "entity_id": str(uuid4()),
                    "operation": "create",
                    "payload": {"text": "missing dialog and timestamps"},
                }
            ],
        },
    )
    assert response.status_code == 200
    result = response.json()["results"][0]
    assert result["status"] == "rejected"
    assert result["error"]["code"] == "INVALID_SYNC_PAYLOAD"


def test_manifest_cursor_does_not_skip_change_committed_after_snapshot(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pretty_listener_backend.db.base import utc_now
    from pretty_listener_backend.db.models import SyncChange
    from pretty_listener_backend.domain.schemas import DialogCreate
    from pretty_listener_backend.domain.service import DomainService
    from pretty_listener_backend.sync.service import SyncService

    device_id = register_device(client, "manifest-snapshot")
    original = SyncService._latest_change_map
    inserted = uuid4()

    async def concurrent_change(service: SyncService) -> dict[tuple[str, UUID], SyncChange]:
        snapshot = await original(service)
        async with client.app.state.database.session_factory() as writer:
            await DomainService(
                writer, service.settings, service.owner_id, "concurrent-manifest-change"
            ).create_dialog(DialogCreate(id=inserted, title="Concurrent", started_at=utc_now()))
            await writer.commit()
        return snapshot

    monkeypatch.setattr(SyncService, "_latest_change_map", concurrent_change)
    manifest = client.post(
        "/v1/sync/bootstrap/manifest",
        headers=headers(),
        json={"device_id": device_id, "entities": []},
    )
    assert manifest.status_code == 200, manifest.text
    assert inserted not in {
        UUID(item["entity_id"]) for item in manifest.json()["download_required"]
    }
    changes = client.get(
        "/v1/sync/changes", headers=headers(), params={"cursor": manifest.json()["cursor"]}
    ).json()["changes"]
    assert inserted in {UUID(item["entity_id"]) for item in changes}
