from __future__ import annotations

import base64
import json
from datetime import UTC, datetime, timedelta
from typing import cast

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import FastAPI
from fastapi.testclient import TestClient

from pretty_listener_backend.auth.jwt import Authenticator
from pretty_listener_backend.errors import AppError
from pretty_listener_backend.main import create_app
from pretty_listener_backend.settings import AppSettings

from .conftest import headers


def b64uint(value: int) -> str:
    raw = value.to_bytes((value.bit_length() + 7) // 8, "big")
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def test_jwt_validation_and_roles() -> None:
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    public = private_key.public_key().public_numbers()
    jwks = {
        "keys": [
            {
                "kty": "RSA",
                "kid": "test-key",
                "alg": "RS256",
                "use": "sig",
                "n": b64uint(public.n),
                "e": b64uint(public.e),
            }
        ]
    }
    now = datetime.now(UTC)
    claims = {
        "sub": "keycloak-subject",
        "iss": "https://identity.example/realms/pretty-listener",
        "aud": "pretty-listener-api",
        "iat": now,
        "exp": now + timedelta(minutes=5),
        "name": "Keycloak User",
        "email": "user@example.test",
        "preferred_username": "keycloak-user",
        "email_verified": True,
        "nonce": "must-not-be-exposed-as-profile-data",
        "realm_access": {"roles": ["user", "platform_admin", "unknown"]},
    }
    token = jwt.encode(claims, private_key, algorithm="RS256", headers={"kid": "test-key"})
    authenticator = Authenticator(
        AppSettings(
            environment="test",
            auth_mode="keycloak",
            auth_issuer=claims["iss"],
            auth_audience="pretty-listener-api",
        )
    )
    decoded = authenticator.validate_token(token, jwks)
    assert decoded["sub"] == "keycloak-subject"
    assert authenticator.extract_roles(decoded) == frozenset({"user", "platform_admin"})
    assert authenticator.extract_profile_claims(decoded) == {
        "name": "Keycloak User",
        "email": "user@example.test",
        "preferred_username": "keycloak-user",
        "email_verified": True,
    }

    wrong_audience = Authenticator(
        AppSettings(
            environment="test",
            auth_mode="keycloak",
            auth_issuer=claims["iss"],
            auth_audience="other-api",
        )
    )
    with pytest.raises(AppError) as error:
        wrong_audience.validate_token(token, jwks)
    assert error.value.code == "INVALID_ACCESS_TOKEN"


def test_keycloak_bearer_claims_flow_through_me_endpoint(settings: AppSettings) -> None:
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    public = private_key.public_key().public_numbers()
    jwks = {
        "keys": [
            {
                "kty": "RSA",
                "kid": "http-flow-key",
                "alg": "RS256",
                "use": "sig",
                "n": b64uint(public.n),
                "e": b64uint(public.e),
            }
        ]
    }
    issuer = "https://identity.example/realms/pretty-listener"
    now = datetime.now(UTC)
    token = jwt.encode(
        {
            "sub": "keycloak-http-subject",
            "iss": issuer,
            "aud": "pretty-listener-api",
            "iat": now,
            "exp": now + timedelta(minutes=5),
            "name": "HTTP Keycloak User",
            "email": "http-keycloak@example.test",
            "preferred_username": "http-keycloak",
            "picture": "https://images.example.test/user.png",
            "email_verified": True,
            "nonce": "must-not-be-returned",
            "realm_access": {"roles": ["user"]},
        },
        private_key,
        algorithm="RS256",
        headers={"kid": "http-flow-key"},
    )
    keycloak_settings = settings.model_copy(
        update={
            "auth_mode": "keycloak",
            "auth_issuer": issuer,
            "auth_audience": "pretty-listener-api",
        }
    )
    with TestClient(create_app(keycloak_settings)) as keycloak_client:
        application = cast(FastAPI, keycloak_client.app)
        authenticator = application.state.authenticator
        authenticator._jwks = jwks
        authenticator._jwks_expires_at = float("inf")

        missing = keycloak_client.get("/v1/me")
        assert missing.status_code == 401
        assert missing.json()["code"] == "AUTHENTICATION_REQUIRED"

        response = keycloak_client.get(
            "/v1/me",
            headers={"Authorization": f"Bearer {token}"},
        )
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["subject"] == "keycloak-http-subject"
        assert body["claims"] == {
            "name": "HTTP Keycloak User",
            "email": "http-keycloak@example.test",
            "preferred_username": "http-keycloak",
            "picture": "https://images.example.test/user.png",
            "email_verified": True,
        }
        assert "nonce" not in body["claims"]


def test_admin_authorization_audit_and_secret_redaction(client: TestClient) -> None:
    assert client.get("/v1/admin/providers", headers=headers()).status_code == 403
    admin_headers = headers("admin", "platform_admin")
    rejected_secret = client.post(
        "/v1/admin/providers",
        headers=admin_headers,
        json={
            "name": "unsafe",
            "adapter": "openai_compatible",
            "endpoint": "https://stt.example/v1",
            "model": "whisper",
            "api_key": "must-never-be-accepted",
        },
    )
    assert rejected_secret.status_code == 422

    created = client.post(
        "/v1/admin/providers",
        headers=admin_headers,
        json={
            "name": "local-mock",
            "adapter": "mock",
            "capabilities": {"codecs": ["wav"]},
            "secret_namespace": "pretty-listener-app",
            "secret_name": "stt-provider",
            "secret_key": "api-key",
        },
    )
    assert created.status_code == 201, created.text
    body = created.json()
    assert "api_key" not in body
    assert "secret_value" not in body
    assert "must-never-be-accepted" not in json.dumps(body)

    route = client.post(
        "/v1/admin/routes",
        headers=admin_headers,
        json={
            "name": "mock-default",
            "provider_config_id": body["id"],
            "priority": 1,
            "weight": 100,
            "languages": [],
            "task_types": ["transcription"],
            "timeout_seconds": 10,
            "max_attempts": 2,
        },
    )
    assert route.status_code == 201, route.text
    health = client.post(f"/v1/admin/providers/{body['id']}:healthcheck", headers=admin_headers)
    assert health.status_code == 200
    assert health.json()["healthy"] is True

    audit = client.get("/v1/admin/audit", headers=admin_headers)
    assert audit.status_code == 200
    actions = {item["action"] for item in audit.json()}
    assert {"provider.create", "route.create"}.issubset(actions)
    serialized = json.dumps(audit.json())
    assert "must-never-be-accepted" not in serialized
    assert "secret_value" not in serialized


def test_admin_routes_require_admin_ingress_host(client: TestClient) -> None:
    response = client.get(
        "/v1/admin/providers",
        headers={**headers("admin", "platform_admin"), "Host": "api.test"},
    )
    assert response.status_code == 403
    assert response.json()["code"] == "ADMIN_HOST_REQUIRED"


@pytest.mark.parametrize(
    "endpoint",
    [
        "https://operator:must-not-be-stored@stt.example/v1",
        "https://stt.example/v1?api_key=must-not-be-stored",
    ],
)
def test_provider_endpoint_cannot_embed_credentials(
    client: TestClient,
    endpoint: str,
) -> None:
    response = client.post(
        "/v1/admin/providers",
        headers=headers("admin", "platform_admin"),
        json={
            "name": "credential-bearing-endpoint",
            "adapter": "openai_compatible",
            "endpoint": endpoint,
            "model": "whisper",
            "secret_namespace": "pretty-listener-app",
            "secret_name": "stt-provider",
            "secret_key": "api-key",
        },
    )

    assert response.status_code == 400
    assert response.json()["code"] == "INVALID_PROVIDER_CONFIGURATION"
    assert "must-not-be-stored" not in response.text


@pytest.mark.parametrize(
    ("payload", "code"),
    [
        (
            {
                "name": "production-mock",
                "adapter": "mock",
            },
            "INSECURE_PROVIDER_CONFIGURATION",
        ),
        (
            {
                "name": "plaintext-stt",
                "adapter": "openai_compatible",
                "endpoint": "http://stt.example/v1",
                "model": "whisper",
                "secret_namespace": "pretty-listener-app",
                "secret_name": "stt-provider",
                "secret_key": "api-key",
            },
            "INSECURE_PROVIDER_CONFIGURATION",
        ),
        (
            {
                "name": "missing-secret",
                "adapter": "openai_compatible",
                "endpoint": "https://stt.example/v1",
                "model": "whisper",
            },
            "PROVIDER_NOT_CONFIGURED",
        ),
    ],
)
def test_insecure_or_incomplete_production_provider_is_rejected(
    client: TestClient,
    payload: dict[str, object],
    code: str,
) -> None:
    client.app.state.settings.environment = "production"

    response = client.post(
        "/v1/admin/providers",
        headers=headers("admin", "platform_admin"),
        json=payload,
    )

    assert response.status_code == 400
    assert response.json()["code"] == code
