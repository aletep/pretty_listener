from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from pretty_listener_backend.settings import AppSettings


def test_health_and_version(client: TestClient) -> None:
    assert client.get("/health/live").json() == {"status": "ok"}
    ready = client.get("/health/ready")
    assert ready.status_code == 200
    assert ready.json()["checks"]["database"] == "ok"
    version = client.get("/version").json()
    assert version["version"] == "0.1.0"
    assert client.get("/openapi.json").status_code == 200


def test_development_auth_is_rejected_in_production() -> None:
    with pytest.raises(ValidationError):
        AppSettings(environment="production", auth_mode="development")


def test_secure_auth_is_default() -> None:
    assert AppSettings().auth_mode == "keycloak"
