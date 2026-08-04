from __future__ import annotations

from fastapi.testclient import TestClient

from .conftest import headers
from .test_domain_isolation import create_dialog


def test_voiceprint_requires_consent_and_withdrawal_deletes_vectors(client: TestClient) -> None:
    create_dialog(client)
    speaker = client.post(
        "/v1/speakers", headers=headers(), json={"display_name": "Speaker 1"}
    ).json()
    url = f"/v1/speakers/{speaker['id']}/voiceprints"
    payload = {
        "model": "wespeaker",
        "model_version": "1",
        "vector": [0.1, 0.2, 0.3],
        "quality": {"duration_ms": 1200},
    }
    rejected = client.post(url, headers=headers(), json=payload)
    assert rejected.status_code == 403
    assert rejected.json()["code"] == "VOICEPRINT_CONSENT_REQUIRED"

    consent = client.post(
        "/v1/voiceprint-consent",
        headers=headers(),
        json={
            "policy_version": "2026-01",
            "legal_basis_confirmed": True,
            "evidence": {"surface": "desktop"},
        },
    )
    assert consent.status_code == 201, consent.text
    uploaded = client.post(url, headers=headers(), json=payload)
    assert uploaded.status_code == 201, uploaded.text
    assert uploaded.json()["vector"] == [0.1, 0.2, 0.3]

    withdrawal = client.delete("/v1/voiceprint-consent", headers=headers())
    assert withdrawal.status_code == 204
    assert client.get("/v1/voiceprint-consent", headers=headers()).status_code == 404
    after = client.get(url, headers=headers())
    assert after.status_code == 403
    assert after.json()["code"] == "VOICEPRINT_CONSENT_REQUIRED"
