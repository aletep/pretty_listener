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


def test_csv_list_settings_are_read_from_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("CORS_ALLOWED_ORIGINS", "https://app.example, http://localhost:3000")
    monkeypatch.setenv("TRUSTED_HOSTS", "api.example, localhost")

    settings = AppSettings(_env_file=None)

    assert settings.cors_allowed_origins == ["https://app.example", "http://localhost:3000"]
    assert settings.trusted_hosts == ["api.example", "localhost"]


def test_plaintext_service_connections_are_rejected_in_production() -> None:
    with pytest.raises(ValidationError, match="Kafka transport encryption"):
        AppSettings(
            environment="production",
            auth_mode="keycloak",
            auth_issuer="https://identity.example",
            cursor_signing_key="production-cursor-key",
            s3_secret_key="production-s3-secret",
            s3_endpoint_url="https://objects.example",
            redis_url="rediss://redis.example:6380/0",
            database_url="postgresql+asyncpg://user:pass@db.example/app?ssl=require",
        )
