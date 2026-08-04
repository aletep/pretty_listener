from __future__ import annotations

from datetime import UTC, datetime, timedelta

from fastapi.testclient import TestClient

from .conftest import headers


def create_dialog(client: TestClient, user: str = "alice") -> dict[str, object]:
    response = client.post(
        "/v1/dialogs",
        headers=headers(user),
        json={"title": "Planning", "started_at": "2026-08-04T10:00:00Z"},
    )
    assert response.status_code == 201, response.text
    return response.json()


def test_dialog_and_ordered_utterance_crud(client: TestClient) -> None:
    dialog = create_dialog(client)
    dialog_id = dialog["id"]
    base = datetime(2026, 8, 4, 10, tzinfo=UTC)
    utterances = [
        (2, base + timedelta(seconds=10), "third"),
        (1, base, "second by sequence"),
        (0, base, "first by sequence"),
    ]
    for sequence, started, text in utterances:
        response = client.post(
            f"/v1/dialogs/{dialog_id}/utterances",
            headers=headers(),
            json={
                "source": "self",
                "sequence_no": sequence,
                "started_at": started.isoformat(),
                "ended_at": (started + timedelta(seconds=1)).isoformat(),
                "text": text,
            },
        )
        assert response.status_code == 201, response.text

    listed = client.get(f"/v1/dialogs/{dialog_id}/utterances", headers=headers()).json()
    assert [item["text"] for item in listed] == [
        "first by sequence",
        "second by sequence",
        "third",
    ]

    search = client.get(
        f"/v1/dialogs/{dialog_id}/search",
        headers=headers(),
        params={"q": "sequence"},
    )
    assert search.status_code == 200
    assert search.json()["total"] == 2


def test_cross_user_isolation_returns_not_found(client: TestClient) -> None:
    dialog = create_dialog(client, "alice")
    response = client.get(f"/v1/dialogs/{dialog['id']}", headers=headers("bob"))
    assert response.status_code == 404
    assert response.json()["code"] == "RESOURCE_NOT_FOUND"
    assert client.get("/v1/dialogs", headers=headers("bob")).json() == []
