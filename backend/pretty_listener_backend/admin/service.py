from __future__ import annotations

from typing import Any
from urllib.parse import urlsplit
from uuid import UUID

from fastapi.encoders import jsonable_encoder
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from pretty_listener_backend.admin.schemas import (
    AdminJobRead,
    ProviderConfigCreate,
    ProviderConfigPatch,
    ProviderConfigRead,
    ProviderRouteCreate,
    ProviderRoutePatch,
    ProviderRouteRead,
)
from pretty_listener_backend.auth.dependencies import AuthPrincipal
from pretty_listener_backend.db.base import utc_now
from pretty_listener_backend.db.locking import lock_owner
from pretty_listener_backend.db.models import (
    AudioChunk,
    AuditEvent,
    ObjectCleanupTask,
    ProviderConfig,
    ProviderRoute,
    SyncOutbox,
    TranscriptionSession,
)
from pretty_listener_backend.errors import AppError, not_found
from pretty_listener_backend.events.contracts import ChunkQueuedPayload
from pretty_listener_backend.events.outbox import add_outbox_event, add_realtime_event
from pretty_listener_backend.settings import AppSettings
from pretty_listener_backend.storage import ObjectStorage
from pretty_listener_backend.transcription.service import TranscriptionService


class AdminService:
    def __init__(
        self,
        session: AsyncSession,
        settings: AppSettings,
        principal: AuthPrincipal,
        correlation_id: str,
    ) -> None:
        self.session = session
        self.settings = settings
        self.principal = principal
        self.correlation_id = correlation_id

    async def list_providers(self) -> list[ProviderConfig]:
        rows = await self.session.scalars(
            select(ProviderConfig)
            .where(ProviderConfig.deleted_at.is_(None))
            .order_by(ProviderConfig.name, ProviderConfig.id)
        )
        return list(rows)

    async def get_provider(self, provider_id: UUID) -> ProviderConfig:
        provider = await self.session.scalar(
            select(ProviderConfig).where(
                ProviderConfig.id == provider_id,
                ProviderConfig.deleted_at.is_(None),
            )
        )
        if provider is None:
            raise not_found("Provider config")
        return provider

    async def create_provider(self, data: ProviderConfigCreate) -> ProviderConfig:
        self._validate_provider_configuration(
            adapter=data.adapter,
            endpoint=data.endpoint,
            model=data.model,
            enabled=data.enabled,
            secret_namespace=data.secret_namespace,
            secret_name=data.secret_name,
            secret_key=data.secret_key,
        )
        provider = ProviderConfig(**data.model_dump())
        self.session.add(provider)
        await self.session.flush()
        await self.audit(
            "provider.create",
            "provider_config",
            str(provider.id),
            before=None,
            after=self.provider_payload(provider),
        )
        return provider

    async def update_provider(self, provider_id: UUID, data: ProviderConfigPatch) -> ProviderConfig:
        provider = await self.get_provider(provider_id)
        self._require_version(provider.server_version, data.base_version, provider)
        before = self.provider_payload(provider)
        updates = data.model_dump(exclude={"base_version"}, exclude_unset=True)
        self._validate_provider_configuration(
            adapter=provider.adapter,
            endpoint=updates.get("endpoint", provider.endpoint),
            model=updates.get("model", provider.model),
            enabled=updates.get("enabled", provider.enabled),
            secret_namespace=updates.get("secret_namespace", provider.secret_namespace),
            secret_name=updates.get("secret_name", provider.secret_name),
            secret_key=updates.get("secret_key", provider.secret_key),
        )
        for name, value in updates.items():
            setattr(provider, name, value)
        provider.server_version += 1
        provider.updated_at = utc_now()
        await self.session.flush()
        await self.audit(
            "provider.update",
            "provider_config",
            str(provider.id),
            before=before,
            after=self.provider_payload(provider),
        )
        return provider

    async def delete_provider(self, provider_id: UUID) -> ProviderConfig:
        provider = await self.get_provider(provider_id)
        before = self.provider_payload(provider)
        now = utc_now()
        provider.enabled = False
        provider.deleted_at = now
        provider.updated_at = now
        provider.server_version += 1
        await self.session.flush()
        await self.audit(
            "provider.delete",
            "provider_config",
            str(provider.id),
            before=before,
            after={"id": str(provider.id), "deleted_at": now.isoformat()},
        )
        return provider

    async def list_routes(self) -> list[ProviderRoute]:
        rows = await self.session.scalars(
            select(ProviderRoute)
            .where(ProviderRoute.deleted_at.is_(None))
            .order_by(ProviderRoute.priority, ProviderRoute.name, ProviderRoute.id)
        )
        return list(rows)

    async def get_route(self, route_id: UUID) -> ProviderRoute:
        route = await self.session.scalar(
            select(ProviderRoute).where(
                ProviderRoute.id == route_id,
                ProviderRoute.deleted_at.is_(None),
            )
        )
        if route is None:
            raise not_found("Provider route")
        return route

    async def create_route(self, data: ProviderRouteCreate) -> ProviderRoute:
        await self.get_provider(data.provider_config_id)
        route = ProviderRoute(**data.model_dump())
        self.session.add(route)
        await self.session.flush()
        await self.audit(
            "route.create",
            "provider_route",
            str(route.id),
            before=None,
            after=self.route_payload(route),
        )
        return route

    async def update_route(self, route_id: UUID, data: ProviderRoutePatch) -> ProviderRoute:
        route = await self.get_route(route_id)
        self._require_version(route.server_version, data.base_version, route)
        before = self.route_payload(route)
        updates = data.model_dump(exclude={"base_version"}, exclude_unset=True)
        for name, value in updates.items():
            setattr(route, name, value)
        route.server_version += 1
        route.updated_at = utc_now()
        await self.session.flush()
        await self.audit(
            "route.update",
            "provider_route",
            str(route.id),
            before=before,
            after=self.route_payload(route),
        )
        return route

    async def delete_route(self, route_id: UUID) -> ProviderRoute:
        route = await self.get_route(route_id)
        before = self.route_payload(route)
        now = utc_now()
        route.enabled = False
        route.deleted_at = now
        route.updated_at = now
        route.server_version += 1
        await self.session.flush()
        await self.audit(
            "route.delete",
            "provider_route",
            str(route.id),
            before=before,
            after={"id": str(route.id), "deleted_at": now.isoformat()},
        )
        return route

    async def list_jobs(self, state: str | None, limit: int) -> list[TranscriptionSession]:
        query = select(TranscriptionSession)
        if state:
            query = query.where(TranscriptionSession.state == state)
        rows = await self.session.scalars(
            query.order_by(TranscriptionSession.created_at.desc()).limit(limit)
        )
        return list(rows)

    async def get_job(self, job_id: UUID, *, lock: bool = False) -> TranscriptionSession:
        query = select(TranscriptionSession).where(TranscriptionSession.id == job_id)
        if lock:
            owner_id = await self.session.scalar(
                select(TranscriptionSession.owner_id).where(TranscriptionSession.id == job_id)
            )
            if owner_id is None:
                raise not_found("Transcription job")
            # Admin retry/cancel must use the same owner -> session lock order
            # as client requests and workers, including when emitting events.
            await lock_owner(self.session, owner_id)
            query = query.with_for_update().execution_options(populate_existing=True)
        job = await self.session.scalar(query)
        if job is None:
            raise not_found("Transcription job")
        return job

    async def retry_job(
        self,
        job_id: UUID,
        storage: ObjectStorage,
        chunk_ids: list[UUID] | None,
    ) -> tuple[
        TranscriptionSession,
        list[AudioChunk],
        list[AudioChunk],
        list[SyncOutbox],
    ]:
        job = await self.get_job(job_id, lock=True)
        query = select(AudioChunk).where(
            AudioChunk.session_id == job.id,
            AudioChunk.owner_id == job.owner_id,
            AudioChunk.state == "failed",
        )
        if chunk_ids is not None:
            query = query.where(AudioChunk.id.in_(chunk_ids))
        failed_chunks = list(await self.session.scalars(query.order_by(AudioChunk.sequence_no)))
        if not failed_chunks:
            raise AppError(
                "NO_RETRYABLE_CHUNKS",
                "The job has no failed chunks matching the request",
                status_code=409,
            )
        before = AdminJobRead.model_validate(job).model_dump(mode="json")
        now = utc_now()
        job.state = "processing"
        job.terminal_at = None
        job.updated_at = now
        job.server_version += 1
        queued: list[AudioChunk] = []
        reupload_required: list[AudioChunk] = []
        outboxes: list[SyncOutbox] = []
        transcription = TranscriptionService(
            self.session,
            self.settings,
            storage,
            job.owner_id,
            self.correlation_id,
        )
        for chunk in failed_chunks:
            cleanup = await self.session.scalar(
                select(ObjectCleanupTask)
                .where(
                    ObjectCleanupTask.chunk_id == chunk.id,
                    ObjectCleanupTask.generation == chunk.generation,
                )
                .with_for_update()
            )
            object_available = cleanup is None or cleanup.state in {"pending", "cancelled"}
            if cleanup is not None and cleanup.state == "pending":
                cleanup.state = "cancelled"
                cleanup.updated_at = now
            if object_available:
                try:
                    await storage.head(chunk.object_key)
                except AppError:
                    object_available = False
            chunk.generation += 1
            chunk.terminal_at = None
            chunk.updated_at = now
            chunk.server_version += 1
            chunk.processing_event_id = None
            chunk.processing_token = None
            chunk.processing_lease_until = None
            if not object_available:
                chunk.state = "prepared"
                chunk.object_key = transcription._object_key(
                    job.id,
                    chunk.id,
                    chunk.codec,
                    generation=chunk.generation,
                )
                chunk.sha256 = None
                chunk.size_bytes = None
                chunk.uploaded_at = None
                reupload_required.append(chunk)
                await add_realtime_event(
                    self.session,
                    owner_id=job.owner_id,
                    event_type="transcription.chunk.reupload_required",
                    payload={
                        "session_id": str(job.id),
                        "chunk_id": str(chunk.id),
                        "sequence_no": chunk.sequence_no,
                        "state": "prepared",
                        "generation": chunk.generation,
                    },
                    correlation_id=self.correlation_id,
                )
                continue
            chunk.state = "queued"
            queued.append(chunk)
            payload = ChunkQueuedPayload(
                session_id=job.id,
                chunk_id=chunk.id,
                sequence_no=chunk.sequence_no,
                source=chunk.source,
                device_name=chunk.device_name,
                audio_started_at=chunk.audio_started_at,
                audio_ended_at=chunk.audio_ended_at,
                speaker_id=chunk.speaker_id,
                local_cluster_id=chunk.local_cluster_id,
                codec=chunk.codec,
                sample_rate=chunk.sample_rate,
                channels=chunk.channels,
                sha256=chunk.sha256 or "",
                size_bytes=chunk.size_bytes or 0,
                object_key=chunk.object_key,
                generation=chunk.generation,
            ).model_dump(mode="json")
            outboxes.append(
                await add_outbox_event(
                    self.session,
                    owner_id=job.owner_id,
                    topic=self.settings.kafka_chunks_topic,
                    event_key=str(job.id),
                    event_type="transcription.chunk.queued",
                    payload=payload,
                    correlation_id=self.correlation_id,
                )
            )
            await add_realtime_event(
                self.session,
                owner_id=job.owner_id,
                event_type="transcription.chunk.retrying",
                payload={
                    "session_id": str(job.id),
                    "chunk_id": str(chunk.id),
                    "sequence_no": chunk.sequence_no,
                    "state": "queued",
                    "generation": chunk.generation,
                },
                correlation_id=self.correlation_id,
            )
        if reupload_required:
            job.state = "accepting"
            job.finished_upload_at = None
        await self.session.flush()
        await transcription.refresh_counts(job)
        await self.audit(
            "job.retry",
            "transcription_session",
            str(job.id),
            before=before,
            after=AdminJobRead.model_validate(job).model_dump(mode="json"),
        )
        return job, queued, reupload_required, outboxes

    async def cancel_job(
        self,
        job_id: UUID,
        storage: ObjectStorage,
    ) -> tuple[TranscriptionSession, int]:
        job = await self.get_job(job_id, lock=True)
        before = AdminJobRead.model_validate(job).model_dump(mode="json")
        transcription = TranscriptionService(
            self.session,
            self.settings,
            storage,
            job.owner_id,
            self.correlation_id,
        )
        cancelled, keys = await transcription.cancel(job.id)
        await self.audit(
            "job.cancel",
            "transcription_session",
            str(job.id),
            before=before,
            after=AdminJobRead.model_validate(cancelled).model_dump(mode="json"),
        )
        return cancelled, keys

    async def list_audit(self, limit: int) -> list[AuditEvent]:
        rows = await self.session.scalars(
            select(AuditEvent).order_by(AuditEvent.created_at.desc()).limit(limit)
        )
        return list(rows)

    async def audit(
        self,
        action: str,
        target_type: str,
        target_id: str | None,
        *,
        before: dict[str, Any] | None,
        after: dict[str, Any] | None,
    ) -> AuditEvent:
        event = AuditEvent(
            actor_subject=self.principal.subject,
            actor_roles=sorted(self.principal.roles),
            action=action,
            target_type=target_type,
            target_id=target_id,
            before=jsonable_encoder(before),
            after=jsonable_encoder(after),
            request_id=self.correlation_id,
            correlation_id=self.correlation_id,
        )
        self.session.add(event)
        await self.session.flush()
        return event

    @staticmethod
    def provider_payload(provider: ProviderConfig) -> dict[str, Any]:
        return ProviderConfigRead.model_validate(provider).model_dump(mode="json")

    @staticmethod
    def route_payload(route: ProviderRoute) -> dict[str, Any]:
        return ProviderRouteRead.model_validate(route).model_dump(mode="json")

    def _validate_provider_configuration(
        self,
        *,
        adapter: str,
        endpoint: object,
        model: object,
        enabled: object,
        secret_namespace: object,
        secret_name: object,
        secret_key: object,
    ) -> None:
        secret_reference = (secret_namespace, secret_name, secret_key)
        if any(secret_reference) and not all(secret_reference):
            raise AppError(
                "INVALID_PROVIDER_CONFIGURATION",
                "A provider secret reference requires namespace, name, and key",
                status_code=400,
            )
        if adapter == "openai_compatible" and bool(enabled):
            if not endpoint or not model or not all(secret_reference):
                raise AppError(
                    "PROVIDER_NOT_CONFIGURED",
                    "An enabled provider requires endpoint, model, and a complete secret reference",
                    status_code=400,
                )
        parsed_endpoint = urlsplit(str(endpoint or ""))
        if adapter == "openai_compatible" and endpoint:
            if (
                parsed_endpoint.scheme.lower() not in {"http", "https"}
                or parsed_endpoint.hostname is None
                or parsed_endpoint.username is not None
                or parsed_endpoint.password is not None
                or bool(parsed_endpoint.query)
                or bool(parsed_endpoint.fragment)
            ):
                raise AppError(
                    "INVALID_PROVIDER_CONFIGURATION",
                    "The provider endpoint must be an HTTP base URL without embedded credentials",
                    status_code=400,
                )
        if self.settings.environment != "production":
            return
        if adapter == "mock":
            raise AppError(
                "INSECURE_PROVIDER_CONFIGURATION",
                "Mock transcription providers are forbidden in production",
                status_code=400,
            )
        if parsed_endpoint.scheme.lower() != "https" or parsed_endpoint.hostname is None:
            raise AppError(
                "INSECURE_PROVIDER_CONFIGURATION",
                "Production transcription provider endpoints must use HTTPS",
                status_code=400,
            )

    @staticmethod
    def _require_version(actual: int, base: int, entity: Any) -> None:
        if actual != base:
            raise AppError(
                "SYNC_VERSION_CONFLICT",
                "The configuration changed concurrently",
                status_code=409,
                details={"current_version": actual, "entity_id": str(entity.id)},
            )
