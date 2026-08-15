from __future__ import annotations

import asyncio
from typing import Any

from sqlalchemy import select

from pretty_listener_backend.db import Database
from pretty_listener_backend.db.base import utc_now
from pretty_listener_backend.db.models import ProviderConfig, ProviderRoute
from pretty_listener_backend.logging import configure_logging, get_logger
from pretty_listener_backend.settings import AppSettings, get_settings

from .router import ProviderRegistry


async def bootstrap_provider(settings: AppSettings) -> bool:
    """Create or reconcile the initial provider and route without storing its secret."""
    if not settings.bootstrap_provider_enabled:
        return False
    database = Database(settings)
    changed = False
    try:
        async with database.session_factory() as session, session.begin():
            provider = await session.scalar(
                select(ProviderConfig)
                .where(ProviderConfig.name == settings.bootstrap_provider_name)
                .with_for_update()
            )
            provider_values: dict[str, Any] = {
                "adapter": "openai_compatible",
                "endpoint": settings.bootstrap_provider_endpoint,
                "model": settings.bootstrap_provider_model,
                "capabilities": {},
                "enabled": True,
                "secret_namespace": settings.bootstrap_provider_secret_namespace,
                "secret_name": settings.bootstrap_provider_secret_name,
                "secret_key": settings.bootstrap_provider_secret_key,
                "deleted_at": None,
            }
            if provider is None:
                provider = ProviderConfig(
                    name=settings.bootstrap_provider_name,
                    **provider_values,
                )
                session.add(provider)
                changed = True
            else:
                changed |= _reconcile(provider, provider_values)
            await session.flush()

            # This checks production endpoint policy and proves that the secret
            # reference resolves, while keeping the credential out of the DB.
            ProviderRegistry(settings).get(provider)

            route = await session.scalar(
                select(ProviderRoute)
                .where(ProviderRoute.name == settings.bootstrap_route_name)
                .with_for_update()
            )
            route_values: dict[str, Any] = {
                "provider_config_id": provider.id,
                "enabled": True,
                "priority": settings.bootstrap_route_priority,
                "weight": settings.bootstrap_route_weight,
                "languages": [],
                "task_types": [],
                "timeout_seconds": settings.bootstrap_route_timeout_seconds,
                "max_attempts": settings.bootstrap_route_max_attempts,
                "constraints": {},
                "deleted_at": None,
            }
            if route is None:
                session.add(
                    ProviderRoute(
                        name=settings.bootstrap_route_name,
                        **route_values,
                    )
                )
                changed = True
            else:
                changed |= _reconcile(route, route_values)
        return changed
    finally:
        await database.dispose()


def _reconcile(entity: ProviderConfig | ProviderRoute, values: dict[str, Any]) -> bool:
    updates = {name: value for name, value in values.items() if getattr(entity, name) != value}
    if not updates:
        return False
    for name, value in updates.items():
        setattr(entity, name, value)
    entity.server_version += 1
    entity.updated_at = utc_now()
    return True


async def async_run() -> None:
    settings = get_settings()
    configure_logging(settings.log_level)
    changed = await bootstrap_provider(settings)
    get_logger().info("provider_bootstrap_completed", changed=changed)


def run() -> None:
    asyncio.run(async_run())


if __name__ == "__main__":
    run()
