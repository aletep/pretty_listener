from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import uvicorn
from fastapi import FastAPI
from redis.asyncio import Redis
from starlette.middleware.cors import CORSMiddleware
from starlette.middleware.trustedhost import TrustedHostMiddleware

from pretty_listener_backend.api.account import router as account_router
from pretty_listener_backend.api.admin import router as admin_router
from pretty_listener_backend.api.domain import router as domain_router
from pretty_listener_backend.api.health import router as health_router
from pretty_listener_backend.api.realtime import router as realtime_router
from pretty_listener_backend.api.sync import router as sync_router
from pretty_listener_backend.api.transcription import router as transcription_router
from pretty_listener_backend.api.voiceprints import router as voiceprints_router
from pretty_listener_backend.auth.jwt import Authenticator
from pretty_listener_backend.db import Database
from pretty_listener_backend.errors import AppError, app_error_handler
from pretty_listener_backend.events.bus import build_event_bus
from pretty_listener_backend.logging import configure_logging
from pretty_listener_backend.middleware import CorrelationIdMiddleware, RateLimitMiddleware
from pretty_listener_backend.settings import AppSettings, get_settings
from pretty_listener_backend.storage import build_object_storage
from pretty_listener_backend.summary import build_summary_provider


def create_app(settings: AppSettings | None = None) -> FastAPI:
    resolved_settings = settings or get_settings()
    configure_logging(resolved_settings.log_level)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        database = Database(resolved_settings)
        app.state.database = database
        app.state.authenticator = Authenticator(resolved_settings)
        app.state.object_storage = build_object_storage(resolved_settings)
        app.state.summary_provider = build_summary_provider(resolved_settings)
        app.state.event_bus = build_event_bus(resolved_settings)
        app.state.redis = (
            Redis.from_url(resolved_settings.redis_url, decode_responses=True)
            if resolved_settings.redis_enabled
            else None
        )
        await app.state.event_bus.start()
        if resolved_settings.auto_create_schema:
            await database.create_schema()
        try:
            yield
        finally:
            if app.state.redis is not None:
                await app.state.redis.aclose()
            await app.state.event_bus.stop()
            await database.dispose()

    app = FastAPI(
        title=resolved_settings.app_name,
        version=resolved_settings.app_version,
        lifespan=lifespan,
        openapi_url="/openapi.json",
        docs_url="/docs",
    )
    app.state.settings = resolved_settings
    app.add_middleware(CorrelationIdMiddleware)
    app.add_middleware(RateLimitMiddleware)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=resolved_settings.trusted_hosts)
    if resolved_settings.cors_allowed_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=resolved_settings.cors_allowed_origins,
            allow_credentials=True,
            allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
            allow_headers=[
                "Authorization",
                "Content-Type",
                "Idempotency-Key",
                "X-Correlation-ID",
            ],
            expose_headers=["Idempotent-Replayed", "X-Correlation-ID"],
        )
    app.add_exception_handler(AppError, app_error_handler)  # type: ignore[arg-type]
    app.include_router(health_router)
    app.include_router(account_router)
    app.include_router(domain_router)
    app.include_router(voiceprints_router)
    app.include_router(sync_router)
    app.include_router(transcription_router)
    app.include_router(realtime_router)
    app.include_router(admin_router)
    return app


app = create_app()


def run() -> None:
    uvicorn.run(
        "pretty_listener_backend.main:app",
        host="0.0.0.0",
        port=8000,
        reload=False,
    )


def application_state(app_instance: FastAPI) -> dict[str, Any]:
    """Small test/debug helper without exposing secret settings."""
    return {
        "title": app_instance.title,
        "version": app_instance.version,
    }


if __name__ == "__main__":
    run()
