from __future__ import annotations

import base64
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from pretty_listener_backend.main import create_app
from pretty_listener_backend.settings import AppSettings


@pytest.fixture
def settings(tmp_path: pytest.TempPathFactory) -> AppSettings:
    database_path = tmp_path / "backend-test.sqlite3"  # type: ignore[operator]
    return AppSettings(
        environment="test",
        auth_mode="development",
        database_url=f"sqlite+aiosqlite:///{database_path}",
        auto_create_schema=True,
        object_storage_backend="memory",
        event_bus_backend="memory",
        redis_enabled=False,
        voiceprint_master_key=base64.b64encode(b"v" * 32).decode(),
        cursor_signing_key="test-cursor-signing-key",
        verify_uploaded_objects=True,
        trusted_hosts=["localhost", "127.0.0.1", "testserver", "api.test"],
        log_level="WARNING",
    )


@pytest.fixture
def client(settings: AppSettings) -> Iterator[TestClient]:
    with TestClient(create_app(settings)) as test_client:
        yield test_client


def headers(user: str = "alice", roles: str = "user") -> dict[str, str]:
    return {"X-Dev-User": user, "X-Dev-Roles": roles}
