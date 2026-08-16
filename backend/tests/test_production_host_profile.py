from __future__ import annotations

import json
import re
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

from pretty_listener_backend.settings import AppSettings

REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
PROFILE_ROOT = REPOSITORY_ROOT / "infra/production-host"


def _env_values(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        key, separator, value = line.partition("=")
        assert separator and key
        values[key.lower()] = value
    return values


def _oidc_client(realm: dict[str, object], client_id: str) -> dict[str, object]:
    clients = realm["clients"]
    assert isinstance(clients, list)
    return next(
        client
        for client in clients
        if isinstance(client, dict) and client.get("clientId") == client_id
    )


def test_aiosqlite_is_a_runtime_dependency_for_the_container() -> None:
    pyproject = tomllib.loads(
        (REPOSITORY_ROOT / "backend/pyproject.toml").read_text(encoding="utf-8")
    )
    runtime_dependencies = pyproject["project"]["dependencies"]
    development_dependencies = pyproject["project"]["optional-dependencies"]["dev"]

    assert "aiosqlite>=0.20,<1" in runtime_dependencies
    assert "aiosqlite>=0.20,<1" not in development_dependencies


def test_bridge_settings_are_explicitly_staging_and_not_production() -> None:
    example_path = PROFILE_ROOT / "env/backend.env.example"
    example = example_path.read_text(encoding="utf-8")
    assert example.count("__GENERATE_AT_INSTALL__") == 2
    values = _env_values(example_path)
    settings = AppSettings(**values)

    assert settings.environment == "staging"
    assert settings.auth_mode == "keycloak"
    assert settings.database_url.startswith("sqlite+aiosqlite:////")
    assert settings.object_storage_backend == "memory"
    assert settings.event_bus_backend == "memory"
    assert settings.redis_enabled is False
    assert settings.readiness_check_transcription_provider is False
    assert settings.readiness_check_summary_provider is False

    values["environment"] = "production"
    with pytest.raises(ValueError):
        AppSettings(**values)


def test_podman_units_are_loopback_only_and_resource_limited() -> None:
    backend = (PROFILE_ROOT / "systemd/pretty-listener-backend.service").read_text(encoding="utf-8")
    keycloak = (PROFILE_ROOT / "systemd/pretty-listener-keycloak.service").read_text(
        encoding="utf-8"
    )

    assert "--network=host" in backend
    assert "--host 127.0.0.1 --port 18000" in backend
    assert "--memory=320m" in backend and "--cpus=0.75" in backend
    assert "--workers 1" in backend
    assert "podman rm --force pretty-listener-backend-migrate" in backend
    assert "--network=host" in keycloak
    assert "--env=KC_HTTP_HOST=127.0.0.1" in keycloak
    assert "--env=KC_HTTP_PORT=18080" in keycloak
    assert "--memory=768m" in keycloak and "--cpus=0.75" in keycloak
    assert re.search(r"quay\.io/keycloak/keycloak@sha256:[0-9a-f]{64}", keycloak)
    assert "--volume=/var/lib/pretty-listener/keycloak/h2:/opt/keycloak/data/h2:Z" in keycloak


def test_production_realm_overlay_replaces_only_web_public_urls() -> None:
    command = [
        sys.executable,
        str(PROFILE_ROOT / "scripts/render-keycloak-realm.py"),
        "--base",
        str(REPOSITORY_ROOT / "infra/keycloak/pretty-listener-realm.json"),
        "--overlay",
        str(PROFILE_ROOT / "keycloak/realm-overlay.json"),
    ]
    rendered = json.loads(
        subprocess.run(command, check=True, capture_output=True, text=True).stdout
    )

    assert rendered["sslRequired"] == "external"
    assert rendered["bruteForceProtected"] is True
    assert rendered["permanentLockout"] is False
    assert rendered["failureFactor"] == 5
    assert rendered["maxFailureWaitSeconds"] == 900
    web = _oidc_client(rendered, "pretty-listener-web")
    desktop = _oidc_client(rendered, "pretty-listener-desktop")
    mobile = _oidc_client(rendered, "pretty-listener-mobile")
    assert web["redirectUris"] == ["https://prettylistener.ru/app/*"]
    assert web["webOrigins"] == ["https://prettylistener.ru"]
    assert desktop["redirectUris"] == ["http://127.0.0.1:*"]
    assert mobile["redirectUris"] == ["http://127.0.0.1:43871/"]


def test_nginx_keeps_future_domains_isolated() -> None:
    nginx = (PROFILE_ROOT / "nginx/prettylistener.ru.conf").read_text(encoding="utf-8")

    assert re.search(r"listen 80 default_server;.*?server_name _;.*?return 444;", nginx, re.S)
    assert not re.search(r"^\s*ssl_reject_handshake\b", nginx, re.M)
    assert re.search(r"listen 443 ssl default_server;.*?server_name _;.*?return 444;", nginx, re.S)
    assert "proxy_pass http://127.0.0.1:18000/;" in nginx
    assert "proxy_pass http://127.0.0.1:18080;" in nginx
    assert "location ^~ /auth/" in nginx
    assert not re.search(r"^\s*location /auth/", nginx, re.M)
    assert "location ^~ /api/v1/admin/" in nginx
    assert "location ^~ /auth/admin/" in nginx
    assert "location ^~ /auth/realms/master/" in nginx
    assert "$proxy_add_x_forwarded_for" not in nginx
    assert nginx.count("proxy_set_header X-Forwarded-For $remote_addr;") == 2
    assert "location ^~ /.well-known/acme-challenge/" in nginx
    assert "root /var/www/prettylistener/acme;" in nginx
    assert "root /var/www/prettylistener/site;" in nginx
    assert "try_files $uri /app/index.html;" in nginx
    assert "location = /app/flutter_service_worker.js" in nginx
    assert nginx.count('Cache-Control "public, max-age=31536000, immutable"') >= 5
    assert nginx.count('add_header Strict-Transport-Security "max-age=31536000" always;') == 9
    assert "application/vnd.android.package-archive" in nginx
    assert "application/vnd.debian.binary-package" in nginx
    assert nginx.count("types { }") == 3
    content_disposition = 'Content-Disposition "attachment; filename=\\"$download_file\\"" always;'
    assert nginx.count(content_disposition) == 3
