from __future__ import annotations

import base64

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from pretty_listener_backend.settings import AppSettings


def production_settings(**overrides: object) -> AppSettings:
    values: dict[str, object] = {
        "environment": "production",
        "auth_mode": "keycloak",
        "auth_issuer": "https://identity.example/realms/pretty-listener",
        "auth_jwks_url": "https://identity.example/realms/pretty-listener/certs",
        "cursor_signing_key": "p" * 32,
        "voiceprint_master_key": base64.b64encode(b"v" * 32).decode(),
        "s3_secret_key": "production-s3-secret",
        "s3_access_key": "production-s3-access",
        "s3_bucket": "production-audio",
        "s3_endpoint_url": "https://objects.internal.example",
        "s3_public_endpoint_url": "https://objects.example",
        "kafka_security_protocol": "SSL",
        "kafka_bootstrap_servers": "kafka.internal.example:9093",
        "redis_url": "rediss://redis.example:6380/0",
        "database_url": "postgresql+asyncpg://user:pass@db.example/app?ssl=require",
        "summary_provider": "openai_compatible",
        "summary_endpoint_url": "https://summary.example/v1",
        "summary_model": "summary-model",
        "summary_api_key": "production-summary-secret",
        "cors_allowed_origins": ["https://app.example"],
        "trusted_hosts": ["api.example", "admin.example"],
        "admin_allowed_hosts": ["admin.example"],
    }
    values.update(overrides)
    return AppSettings(**values)  # type: ignore[arg-type]


def test_health_and_version(client: TestClient) -> None:
    assert client.get("/health/live").json() == {"status": "ok"}
    ready = client.get("/health/ready")
    assert ready.status_code == 200
    assert ready.json()["checks"] == {
        "database": "ok",
        "object_storage": "ok",
        "transcription_provider": "ok",
        "summary_provider": "ok",
    }
    version = client.get("/version").json()
    assert version["version"] == "0.1.0"
    openapi = client.get("/openapi.json")
    assert openapi.status_code == 200
    schema = openapi.json()
    assert schema["components"]["securitySchemes"]["HTTPBearer"] == {
        "type": "http",
        "scheme": "bearer",
    }
    assert schema["paths"]["/v1/me"]["get"]["security"] == [{"HTTPBearer": []}]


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
        production_settings(kafka_security_protocol="PLAINTEXT")


@pytest.mark.parametrize(
    ("override", "message"),
    [
        ({"auth_jwks_url": "http://identity.example/certs"}, "JWKS endpoint"),
        (
            {"auth_jwks_url": "https://identity.example/certs?token=must-not-leak"},
            "JWKS endpoint",
        ),
        ({"s3_public_endpoint_url": "http://objects.example"}, "public S3 endpoint"),
        ({"s3_endpoint_url": "https://operator:secret@objects.example"}, "S3 TLS"),
        ({"summary_provider": "mock"}, "remote summary provider"),
        ({"summary_endpoint_url": "http://summary.example/v1"}, "summary provider endpoint"),
        (
            {"summary_endpoint_url": "https://summary.example/v1?api_key=must-not-leak"},
            "summary provider endpoint",
        ),
        ({"summary_model": "CHANGE_ME"}, "SUMMARY_MODEL"),
        ({"summary_model": "replace-me-summary-model"}, "SUMMARY_MODEL"),
        ({"summary_api_key": None}, "SUMMARY_API_KEY"),
        ({"summary_api_key": "CHANGE_ME"}, "SUMMARY_API_KEY"),
        ({"summary_api_key": "replace-me-summary-key"}, "SUMMARY_API_KEY"),
        ({"auto_create_schema": True}, "AUTO_CREATE_SCHEMA"),
        ({"s3_access_key": "CHANGE_ME"}, "S3_ACCESS_KEY"),
        ({"s3_access_key": "pretty_listener"}, "S3_ACCESS_KEY"),
        ({"s3_secret_key": "replace-me-s3-secret"}, "S3_SECRET_KEY"),
        ({"s3_bucket": "CHANGE_ME"}, "S3_BUCKET"),
        ({"s3_endpoint_url": "https://objects.example.invalid"}, "S3_ENDPOINT_URL"),
        (
            {"s3_public_endpoint_url": "https://objects.example.invalid"},
            "S3_PUBLIC_ENDPOINT_URL",
        ),
        (
            {"kafka_bootstrap_servers": "kafka.example.invalid:9093"},
            "KAFKA_BOOTSTRAP_SERVERS",
        ),
        ({"redis_url": "rediss://redis.example.invalid:6380/0"}, "REDIS_URL"),
        (
            {"redis_url": "rediss://redis.example:6380/0?ssl_cert_reqs=none"},
            "Redis TLS",
        ),
        (
            {"database_url": ("postgresql+asyncpg://user:pass@db.example.invalid/app?ssl=require")},
            "DATABASE_URL",
        ),
        (
            {"database_url": ("postgresql+asyncpg://CHANGE_ME:pass@db.example/app?ssl=require")},
            "DATABASE_URL",
        ),
        ({"object_storage_backend": "memory"}, "Persistent S3"),
        ({"event_bus_backend": "memory"}, "persistent Kafka"),
        ({"redis_enabled": False}, "Redis is required"),
        ({"database_url": "sqlite+aiosqlite:///production.db"}, "PostgreSQL"),
        (
            {"database_url": "postgresql+asyncpg://ssl=require@db.example/app"},
            "PostgreSQL",
        ),
        ({"cors_allowed_origins": ["*"]}, "Wildcard CORS"),
        ({"cors_allowed_origins": []}, "CORS_ALLOWED_ORIGINS"),
        ({"cors_allowed_origins": ["http://app.example"]}, "CORS origins"),
        ({"cors_allowed_origins": ["https://app.example/path"]}, "CORS origins"),
        (
            {"cors_allowed_origins": ["https://app.example.invalid"]},
            "CORS_ALLOWED_ORIGINS",
        ),
        ({"trusted_hosts": ["*"]}, "trusted hosts"),
        ({"admin_allowed_hosts": ["*"]}, "admin ingress hosts"),
        (
            {"auth_issuer": "https://identity.example.invalid/realms/app"},
            "AUTH_ISSUER",
        ),
        ({"trusted_hosts": ["api.example.invalid"]}, "TRUSTED_HOSTS"),
        ({"auth_audience": "CHANGE_ME"}, "AUTH_AUDIENCE"),
        ({"readiness_check_object_storage": False}, "readiness checks"),
        ({"readiness_check_transcription_provider": False}, "readiness checks"),
        ({"readiness_check_summary_provider": False}, "readiness checks"),
        ({"verify_uploaded_objects": False}, "object verification"),
        ({"kafka_security_protocol": "SASL_SSL"}, "Kafka SASL credentials"),
        (
            {
                "kafka_security_protocol": "SASL_SSL",
                "kafka_sasl_username": "service-account",
                "kafka_sasl_password": "CHANGE_ME",
            },
            "release placeholders",
        ),
    ],
)
def test_insecure_production_configuration_is_rejected(
    override: dict[str, object],
    message: str,
) -> None:
    with pytest.raises(ValidationError, match=message):
        production_settings(**override)


@pytest.mark.parametrize(
    "cursor_signing_key",
    [
        "short",
        "CHANGE_ME",
        "replace-me-with-a-long-production-cursor-key",
        "change-this-development-cursor-key",
    ],
)
def test_placeholder_or_short_cursor_key_is_rejected_in_production(
    cursor_signing_key: str,
) -> None:
    with pytest.raises(ValidationError, match="CURSOR_SIGNING_KEY"):
        production_settings(cursor_signing_key=cursor_signing_key)


@pytest.mark.parametrize(
    "voiceprint_master_key",
    [None, "not-base64", base64.b64encode(b"too-short").decode()],
)
def test_invalid_voiceprint_key_is_rejected_in_production(
    voiceprint_master_key: str | None,
) -> None:
    with pytest.raises(ValidationError, match="VOICEPRINT_MASTER_KEY"):
        production_settings(voiceprint_master_key=voiceprint_master_key)


def test_secure_production_configuration_is_accepted() -> None:
    settings = production_settings()

    assert settings.environment == "production"
    assert settings.summary_provider == "openai_compatible"


def test_production_provider_bootstrap_requires_the_referenced_secret(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bootstrap = {
        "bootstrap_provider_enabled": True,
        "bootstrap_provider_name": "primary-stt",
        "bootstrap_provider_endpoint": "https://speech.example/v1",
        "bootstrap_provider_model": "whisper-large-v3",
        "bootstrap_provider_secret_namespace": "production",
        "bootstrap_provider_secret_name": "speech",
        "bootstrap_provider_secret_key": "api-key",
        "bootstrap_route_name": "primary-stt-route",
    }
    monkeypatch.delenv("PL_PROVIDER_SECRET__PRODUCTION__SPEECH__API_KEY", raising=False)
    with pytest.raises(ValidationError, match="PL_PROVIDER_SECRET"):
        production_settings(**bootstrap)

    monkeypatch.setenv(
        "PL_PROVIDER_SECRET__PRODUCTION__SPEECH__API_KEY",
        "production-provider-secret",
    )
    assert production_settings(**bootstrap).bootstrap_provider_enabled is True


def test_provider_bootstrap_rejects_nonportable_secret_reference_segments(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(
        "PL_PROVIDER_SECRET__PRODUCTION__SPEECH__API.KEY",
        "production-provider-secret",
    )
    with pytest.raises(ValidationError, match="portable environment-name segments"):
        production_settings(
            bootstrap_provider_enabled=True,
            bootstrap_provider_name="primary-stt",
            bootstrap_provider_endpoint="https://speech.example/v1",
            bootstrap_provider_model="whisper-large-v3",
            bootstrap_provider_secret_namespace="production",
            bootstrap_provider_secret_name="speech",
            bootstrap_provider_secret_key="api.key",
            bootstrap_route_name="primary-stt-route",
        )


@pytest.mark.parametrize(
    ("attribute", "check"),
    [
        ("object_storage", "object_storage"),
        ("summary_provider", "summary_provider"),
    ],
)
def test_readiness_reports_dependency_failure_without_internal_details(
    client: TestClient,
    attribute: str,
    check: str,
) -> None:
    class UnavailableDependency:
        async def healthcheck(self) -> None:
            raise RuntimeError("sensitive upstream failure")

    setattr(client.app.state, attribute, UnavailableDependency())

    response = client.get("/health/ready")

    assert response.status_code == 503
    assert response.json()["status"] == "not_ready"
    assert response.json()["checks"][check] == "unavailable"
    assert "sensitive" not in response.text
