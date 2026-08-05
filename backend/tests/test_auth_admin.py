from __future__ import annotations

import base64
import json
from datetime import UTC, datetime, timedelta

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient

from pretty_listener_backend.auth.jwt import Authenticator
from pretty_listener_backend.errors import AppError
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
