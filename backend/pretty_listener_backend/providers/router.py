from __future__ import annotations

import hashlib
import math
import os
from dataclasses import dataclass
from urllib.parse import urlsplit
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from pretty_listener_backend.db.models import ProviderConfig, ProviderRoute
from pretty_listener_backend.errors import AppError
from pretty_listener_backend.settings import AppSettings

from .base import SpeechToTextProvider
from .mock import MockSttProvider
from .openai_compatible import OpenAICompatibleProvider


@dataclass(frozen=True)
class ProviderCandidate:
    config_id: UUID | None
    name: str
    model: str | None
    provider: SpeechToTextProvider
    timeout_seconds: float
    max_attempts: int
    priority: int
    weight: int


class ProviderRegistry:
    def __init__(self, settings: AppSettings) -> None:
        self.settings = settings
        self._instances: dict[UUID, tuple[int, SpeechToTextProvider]] = {}
        self.mock = MockSttProvider()

    def get(self, config: ProviderConfig) -> SpeechToTextProvider:
        existing = self._instances.get(config.id)
        if existing is not None and existing[0] == config.server_version:
            return existing[1]
        if self.settings.environment == "production":
            if config.adapter == "mock":
                raise AppError(
                    "INSECURE_PROVIDER_CONFIGURATION",
                    "Mock transcription providers are forbidden in production",
                    status_code=503,
                )
            endpoint = urlsplit(config.endpoint or "")
            if (
                endpoint.scheme.lower() != "https"
                or endpoint.hostname is None
                or endpoint.username is not None
                or endpoint.password is not None
                or bool(endpoint.query)
                or bool(endpoint.fragment)
            ):
                raise AppError(
                    "INSECURE_PROVIDER_CONFIGURATION",
                    "Production transcription provider endpoints must be "
                    "credential-free HTTPS base URLs",
                    status_code=503,
                )
        if config.adapter == "mock":
            provider: SpeechToTextProvider = MockSttProvider(name=config.name)
        elif config.adapter == "openai_compatible":
            secret = self._resolve_secret(config)
            if not config.endpoint or not config.model or secret is None:
                raise AppError(
                    "PROVIDER_NOT_CONFIGURED",
                    "The provider endpoint, model, or secret reference is unavailable",
                    status_code=503,
                )
            provider = OpenAICompatibleProvider(config.endpoint, config.model, secret)
        else:
            raise AppError(
                "UNKNOWN_PROVIDER_ADAPTER",
                "The configured provider adapter is not installed",
                status_code=503,
                details={"adapter": config.adapter},
            )
        # Provider configuration is mutable through the admin API. Caching only
        # by UUID would keep sending audio to a rotated endpoint/model until the
        # worker restarted, so the persisted optimistic-lock version is part of
        # the cache identity.
        self._instances[config.id] = (config.server_version, provider)
        return provider

    def _resolve_secret(self, config: ProviderConfig) -> str | None:
        if not config.secret_name or not config.secret_key:
            return None
        parts = [
            self.settings.provider_secret_prefix,
            config.secret_namespace or "default",
            config.secret_name,
            config.secret_key,
        ]
        env_name = "__".join(part.upper().replace("-", "_") for part in parts)
        return os.environ.get(env_name)


class ProviderRouter:
    def __init__(self, settings: AppSettings, registry: ProviderRegistry | None = None) -> None:
        self.settings = settings
        self.registry = registry or ProviderRegistry(settings)

    async def candidates(
        self,
        session: AsyncSession,
        *,
        chunk_id: UUID,
        codec: str,
        language: str | None,
        task_type: str,
    ) -> list[ProviderCandidate]:
        rows = await session.execute(
            select(ProviderRoute, ProviderConfig)
            .join(ProviderConfig, ProviderRoute.provider_config_id == ProviderConfig.id)
            .where(
                ProviderRoute.enabled.is_(True),
                ProviderRoute.deleted_at.is_(None),
                ProviderConfig.enabled.is_(True),
                ProviderConfig.deleted_at.is_(None),
            )
        )
        candidates: list[ProviderCandidate] = []
        for route, config in rows:
            if route.languages and language and language not in route.languages:
                continue
            if route.task_types and task_type not in route.task_types:
                continue
            try:
                provider = self.registry.get(config)
            except AppError:
                continue
            capabilities = provider.capabilities()
            if codec not in capabilities.codecs:
                continue
            health = await provider.healthcheck()
            if not health.healthy:
                continue
            candidates.append(
                ProviderCandidate(
                    config_id=config.id,
                    name=config.name,
                    model=config.model,
                    provider=provider,
                    timeout_seconds=route.timeout_seconds,
                    max_attempts=route.max_attempts,
                    priority=route.priority,
                    weight=max(1, route.weight),
                )
            )
        if not candidates and self.settings.environment in {"development", "test"}:
            return [
                ProviderCandidate(
                    config_id=None,
                    name="mock",
                    model="deterministic-local",
                    provider=self.registry.mock,
                    timeout_seconds=30.0,
                    max_attempts=2,
                    priority=1000,
                    weight=100,
                )
            ]
        return sorted(candidates, key=lambda item: self._sort_key(item, chunk_id))

    @staticmethod
    def _sort_key(candidate: ProviderCandidate, chunk_id: UUID) -> tuple[int, float, str]:
        identifier = str(candidate.config_id or candidate.name)
        digest = hashlib.sha256(f"{chunk_id}:{identifier}".encode()).digest()
        uniform = (int.from_bytes(digest[:8], "big") + 1) / (2**64 + 1)
        weighted_score = -math.log(uniform) / candidate.weight
        return candidate.priority, weighted_score, candidate.name
