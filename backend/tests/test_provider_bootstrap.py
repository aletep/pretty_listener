from __future__ import annotations

from pathlib import Path

import pytest
from sqlalchemy import func, select

from pretty_listener_backend.db import Database
from pretty_listener_backend.db.models import ProviderConfig, ProviderRoute
from pretty_listener_backend.providers.bootstrap import bootstrap_provider
from pretty_listener_backend.settings import AppSettings


async def test_provider_bootstrap_is_idempotent_and_persists_only_secret_reference(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    database_path = tmp_path / "bootstrap.db"
    settings = AppSettings(
        environment="test",
        database_url=f"sqlite+aiosqlite:///{database_path}",
        bootstrap_provider_enabled=True,
        bootstrap_provider_name="primary-stt",
        bootstrap_provider_endpoint="https://speech.example/v1",
        bootstrap_provider_model="whisper-large-v3",
        bootstrap_provider_secret_namespace="production",
        bootstrap_provider_secret_name="speech",
        bootstrap_provider_secret_key="api-key",
        bootstrap_route_name="primary-stt-route",
        bootstrap_route_priority=10,
    )
    monkeypatch.setenv(settings.bootstrap_provider_secret_env_name, "actual-secret")
    database = Database(settings)
    await database.create_schema()
    await database.dispose()

    assert await bootstrap_provider(settings) is True
    assert await bootstrap_provider(settings) is False

    database = Database(settings)
    try:
        async with database.session_factory() as session:
            assert await session.scalar(select(func.count()).select_from(ProviderConfig)) == 1
            assert await session.scalar(select(func.count()).select_from(ProviderRoute)) == 1
            provider = await session.scalar(select(ProviderConfig))
            route = await session.scalar(select(ProviderRoute))
            assert provider is not None
            assert route is not None
            assert provider.secret_namespace == "production"
            assert provider.secret_name == "speech"
            assert provider.secret_key == "api-key"
            assert "actual-secret" not in repr(provider.__dict__)
            assert route.provider_config_id == provider.id
            assert route.priority == 10
    finally:
        await database.dispose()
