from __future__ import annotations

import asyncio
from collections.abc import Awaitable
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Request, status
from fastapi.responses import JSONResponse
from sqlalchemy import select, text

from pretty_listener_backend.db.models import ProviderConfig, ProviderRoute
from pretty_listener_backend.providers import ProviderRouter

router = APIRouter(tags=["health"])


@router.get("/health/live")
async def live() -> dict[str, str]:
    return {"status": "ok"}


@router.get("/health/ready", response_model=None)
async def ready(request: Request) -> Any:
    settings = request.app.state.settings
    probes: list[tuple[str, Awaitable[None]]] = [
        ("database", _probe_database(request)),
    ]
    if request.app.state.redis is not None:
        probes.append(("redis", _probe_redis(request)))
    if settings.readiness_check_object_storage:
        probes.append(("object_storage", _probe_object_storage(request)))
    if settings.readiness_check_transcription_provider:
        probes.append(("transcription_provider", _probe_transcription_provider(request)))
    if settings.readiness_check_summary_provider:
        probes.append(("summary_provider", _probe_summary_provider(request)))
    results = await asyncio.gather(
        *(_run_probe(name, probe, settings.readiness_timeout_seconds) for name, probe in probes)
    )
    checks = dict(results)
    if "unavailable" in checks.values():
        return _not_ready(checks)
    return {"status": "ready", "checks": checks}


async def _run_probe(
    name: str,
    probe: Awaitable[None],
    timeout_seconds: float,
) -> tuple[str, str]:
    try:
        async with asyncio.timeout(timeout_seconds):
            await probe
    except Exception:
        return name, "unavailable"
    return name, "ok"


async def _probe_database(request: Request) -> None:
    async with request.app.state.database.engine.connect() as connection:
        await connection.execute(text("SELECT 1"))


async def _probe_redis(request: Request) -> None:
    await request.app.state.redis.ping()


async def _probe_object_storage(request: Request) -> None:
    await request.app.state.object_storage.healthcheck()


async def _probe_summary_provider(request: Request) -> None:
    await request.app.state.summary_provider.healthcheck()


async def _probe_transcription_provider(request: Request) -> None:
    settings = request.app.state.settings
    async with request.app.state.database.session_factory() as session:
        providers = list(
            await session.scalars(
                select(ProviderConfig)
                .join(
                    ProviderRoute,
                    ProviderRoute.provider_config_id == ProviderConfig.id,
                )
                .where(
                    ProviderConfig.enabled.is_(True),
                    ProviderConfig.deleted_at.is_(None),
                    ProviderRoute.enabled.is_(True),
                    ProviderRoute.deleted_at.is_(None),
                )
                .distinct()
            )
        )
    if not providers:
        if settings.environment == "production":
            raise RuntimeError("No transcription provider configured")
        return

    registry = ProviderRouter(settings).registry
    health_tasks: list[asyncio.Task[Any]] = []
    for provider_config in providers:
        try:
            health_tasks.append(asyncio.create_task(registry.get(provider_config).healthcheck()))
        except Exception:
            continue
    try:
        for completed in asyncio.as_completed(health_tasks):
            try:
                if (await completed).healthy:
                    return
            except Exception:
                continue
    finally:
        for task in health_tasks:
            task.cancel()
        await asyncio.gather(*health_tasks, return_exceptions=True)
    raise RuntimeError("No healthy transcription provider")


def _not_ready(checks: dict[str, str]) -> JSONResponse:
    return JSONResponse(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        content={"status": "not_ready", "checks": checks},
    )


@router.get("/version")
async def version(request: Request) -> dict[str, str]:
    return {
        "name": request.app.state.settings.app_name,
        "version": request.app.state.settings.app_version,
        "environment": request.app.state.settings.environment,
        "time": datetime.now(UTC).isoformat(),
    }
