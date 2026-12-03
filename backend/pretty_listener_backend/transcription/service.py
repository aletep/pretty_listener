from __future__ import annotations

import hashlib
from datetime import timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import case, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from pretty_listener_backend.cleanup import enqueue_audio_cleanup
from pretty_listener_backend.db.base import as_utc, utc_now
from pretty_listener_backend.db.locking import lock_owner
from pretty_listener_backend.db.models import (
    AudioChunk,
    Dialog,
    Speaker,
    SyncOutbox,
    TranscriptionAttempt,
    TranscriptionSession,
    Utterance,
)
from pretty_listener_backend.errors import AppError, not_found
from pretty_listener_backend.events.contracts import ChunkQueuedPayload
from pretty_listener_backend.events.outbox import add_outbox_event, add_realtime_event
from pretty_listener_backend.ids import new_uuid7
from pretty_listener_backend.settings import AppSettings
from pretty_listener_backend.storage import ObjectStorage, PresignedUpload
from pretty_listener_backend.usage import UsageService

from .schemas import (
    ChunkPrepare,
    ChunkUploadComplete,
    SessionCreate,
    SessionRead,
)

TERMINAL_CHUNK_STATES = {"completed", "failed", "cancelled"}
ACTIVE_SESSION_STATES = {"accepting", "processing"}


class TranscriptionService:
    def __init__(
        self,
        session: AsyncSession,
        settings: AppSettings,
        storage: ObjectStorage,
        owner_id: UUID,
        correlation_id: str,
    ) -> None:
        self.session = session
        self.settings = settings
        self.storage = storage
        self.owner_id = owner_id
        self.correlation_id = correlation_id

    async def create_session(self, data: SessionCreate) -> TranscriptionSession:
        # Serialize the count-and-insert decision across API processes. Without
        # this account-row lock, concurrent requests can all observe the same
        # count below the limit and exceed it together.
        await UsageService(self.session, self.settings, self.owner_id).lock_owner()
        active = await self.session.scalar(
            select(func.count(TranscriptionSession.id)).where(
                TranscriptionSession.owner_id == self.owner_id,
                TranscriptionSession.state.in_(ACTIVE_SESSION_STATES),
            )
        )
        if int(active or 0) >= self.settings.max_active_transcription_sessions:
            raise AppError(
                "ACTIVE_SESSION_QUOTA_EXCEEDED",
                "The account has too many active transcription sessions",
                status_code=429,
            )
        dialog = await self.session.scalar(
            select(Dialog.id).where(
                Dialog.id == data.dialog_id,
                Dialog.owner_id == self.owner_id,
                Dialog.deleted_at.is_(None),
            )
        )
        if dialog is None:
            raise not_found("Dialog")
        transcription_session = TranscriptionSession(
            owner_id=self.owner_id,
            dialog_id=data.dialog_id,
            kind=data.kind,
            task_type=data.task_type,
            language=data.language,
            state="accepting",
            correlation_id=self.correlation_id,
        )
        self.session.add(transcription_session)
        await self.session.flush()
        await add_realtime_event(
            self.session,
            owner_id=self.owner_id,
            event_type="transcription.session.created",
            payload={"session_id": str(transcription_session.id), "state": "accepting"},
            correlation_id=self.correlation_id,
        )
        return transcription_session

    async def get_session(
        self,
        session_id: UUID,
        *,
        for_update: bool = False,
    ) -> TranscriptionSession:
        if for_update:
            await lock_owner(self.session, self.owner_id)
        statement = select(TranscriptionSession).where(
            TranscriptionSession.id == session_id,
            TranscriptionSession.owner_id == self.owner_id,
        )
        if for_update:
            statement = statement.with_for_update().execution_options(populate_existing=True)
        transcription_session = await self.session.scalar(statement)
        if transcription_session is None:
            raise not_found("Transcription session")
        return transcription_session

    async def prepare_chunk(
        self, session_id: UUID, data: ChunkPrepare
    ) -> tuple[AudioChunk, PresignedUpload]:
        transcription_session = await self.get_session(session_id, for_update=True)
        if transcription_session.state != "accepting":
            raise AppError(
                "SESSION_NOT_ACCEPTING_CHUNKS",
                "The transcription session no longer accepts chunks",
                status_code=409,
                details={"state": transcription_session.state},
            )
        if (
            data.expected_size_bytes
            and data.expected_size_bytes > self.settings.max_audio_chunk_bytes
        ):
            raise AppError(
                "AUDIO_CHUNK_TOO_LARGE",
                "The audio chunk exceeds the configured size limit",
                status_code=413,
                details={"max_bytes": self.settings.max_audio_chunk_bytes},
            )
        if data.speaker_id is not None:
            speaker = await self.session.scalar(
                select(Speaker.id).where(
                    Speaker.id == data.speaker_id,
                    Speaker.owner_id == self.owner_id,
                    Speaker.deleted_at.is_(None),
                )
            )
            if speaker is None:
                raise not_found("Speaker")
        existing = await self.session.scalar(
            select(AudioChunk).where(
                AudioChunk.owner_id == self.owner_id,
                AudioChunk.session_id == session_id,
                AudioChunk.sequence_no == data.sequence_no,
            )
        )
        if existing is not None:
            chunk = existing
            if data.id is not None and chunk.id != data.id:
                raise AppError(
                    "CHUNK_SEQUENCE_CONFLICT",
                    "The sequence number is already assigned to another chunk",
                    status_code=409,
                )
            mismatched_fields = self._chunk_prepare_mismatched_fields(chunk, data)
            if mismatched_fields:
                raise AppError(
                    "CHUNK_PREPARE_MISMATCH",
                    "The sequence number was already prepared with different metadata",
                    status_code=409,
                    details={"mismatched_fields": mismatched_fields},
                )
            if chunk.state != "prepared":
                # Never mint another upload URL for an object which has already
                # been accepted. Otherwise a replayed prepare request could
                # overwrite audio while a worker is reading it.
                raise AppError(
                    "CHUNK_UPLOAD_ALREADY_COMPLETED",
                    "The chunk upload was already confirmed",
                    status_code=409,
                    details={"chunk_state": chunk.state},
                )
        else:
            entity_id = data.id or new_uuid7()
            collision = await self.session.scalar(
                select(AudioChunk.id).where(AudioChunk.id == entity_id)
            )
            if collision is not None:
                raise AppError(
                    "ENTITY_ID_UNAVAILABLE",
                    "The supplied chunk ID is unavailable",
                    status_code=409,
                )
            object_key = self._object_key(session_id, entity_id, data.codec, generation=1)
            chunk = AudioChunk(
                id=entity_id,
                owner_id=self.owner_id,
                session_id=session_id,
                sequence_no=data.sequence_no,
                source=data.source,
                device_name=data.device_name,
                audio_started_at=data.audio_started_at,
                audio_ended_at=data.audio_ended_at,
                speaker_id=data.speaker_id,
                local_cluster_id=data.local_cluster_id,
                codec=data.codec,
                content_type=data.content_type,
                sample_rate=data.sample_rate,
                channels=data.channels,
                object_key=object_key,
                state="prepared",
                expires_at=utc_now() + timedelta(seconds=self.settings.audio_retention_seconds),
            )
            self.session.add(chunk)
            await self.session.flush()
        presigned = await self.storage.prepare_upload(
            chunk.object_key,
            content_type=chunk.content_type,
            expires_in=self.settings.upload_url_ttl_seconds,
            metadata={
                "session-id": str(session_id),
                "chunk-id": str(chunk.id),
                "owner-id": str(self.owner_id),
            },
        )
        return chunk, presigned

    async def complete_upload(
        self,
        session_id: UUID,
        chunk_id: UUID,
        data: ChunkUploadComplete,
    ) -> tuple[AudioChunk, SyncOutbox | None]:
        transcription_session = await self.get_session(session_id)
        chunk = await self._get_chunk(session_id, chunk_id)
        normalized_hash = data.sha256.lower()
        if chunk.state != "prepared":
            if chunk.sha256 == normalized_hash and chunk.size_bytes == data.size_bytes:
                return chunk, None
            raise AppError(
                "CHUNK_UPLOAD_ALREADY_COMPLETED",
                "The chunk upload was already confirmed with different metadata",
                status_code=409,
            )
        if transcription_session.state != "accepting":
            raise AppError(
                "SESSION_NOT_ACCEPTING_CHUNKS",
                "The transcription session no longer accepts chunks",
                status_code=409,
            )
        if data.size_bytes > self.settings.max_audio_chunk_bytes:
            raise AppError(
                "AUDIO_CHUNK_TOO_LARGE",
                "The audio chunk exceeds the configured size limit",
                status_code=413,
                details={"max_bytes": self.settings.max_audio_chunk_bytes},
            )
        metadata = await self.storage.head(chunk.object_key)
        if metadata.size_bytes != data.size_bytes:
            raise AppError(
                "AUDIO_SIZE_MISMATCH",
                "The uploaded object size does not match the confirmation",
                status_code=409,
            )
        if self.settings.verify_uploaded_objects:
            audio = await self.storage.read(chunk.object_key)
            actual_hash = hashlib.sha256(audio).hexdigest()
            if actual_hash != normalized_hash:
                raise AppError(
                    "AUDIO_HASH_MISMATCH",
                    "The uploaded object SHA-256 does not match the confirmation",
                    status_code=409,
                )
        # Re-read both mutable records under row locks after object-store I/O.
        # This makes a concurrent retry idempotent and serializes count updates
        # with finish/cancel and other chunks in the same session.
        transcription_session = await self.get_session(session_id, for_update=True)
        chunk = await self._get_chunk(session_id, chunk_id, for_update=True)
        if chunk.state != "prepared":
            if chunk.sha256 == normalized_hash and chunk.size_bytes == data.size_bytes:
                return chunk, None
            raise AppError(
                "CHUNK_UPLOAD_ALREADY_COMPLETED",
                "The chunk upload was already confirmed with different metadata",
                status_code=409,
            )
        if transcription_session.state != "accepting":
            raise AppError(
                "SESSION_NOT_ACCEPTING_CHUNKS",
                "The transcription session no longer accepts chunks",
                status_code=409,
            )
        await self._require_audio_quota(data.size_bytes)
        now = utc_now()
        chunk.sha256 = normalized_hash
        chunk.size_bytes = data.size_bytes
        chunk.state = "queued"
        chunk.uploaded_at = now
        chunk.updated_at = now
        chunk.server_version += 1
        transcription_session.accepted_chunks += 1
        transcription_session.updated_at = now
        transcription_session.server_version += 1
        payload = ChunkQueuedPayload(
            session_id=session_id,
            chunk_id=chunk.id,
            sequence_no=chunk.sequence_no,
            source=chunk.source,
            device_name=chunk.device_name,
            audio_started_at=as_utc(chunk.audio_started_at),
            audio_ended_at=as_utc(chunk.audio_ended_at),
            speaker_id=chunk.speaker_id,
            local_cluster_id=chunk.local_cluster_id,
            codec=chunk.codec,
            sample_rate=chunk.sample_rate,
            channels=chunk.channels,
            sha256=normalized_hash,
            size_bytes=data.size_bytes,
            object_key=chunk.object_key,
            generation=chunk.generation,
        ).model_dump(mode="json")
        outbox = await add_outbox_event(
            self.session,
            owner_id=self.owner_id,
            topic=self.settings.kafka_chunks_topic,
            event_key=str(session_id),
            event_type="transcription.chunk.queued",
            payload=payload,
            correlation_id=self.correlation_id,
        )
        await add_realtime_event(
            self.session,
            owner_id=self.owner_id,
            event_type="transcription.chunk.queued",
            payload={
                "session_id": str(session_id),
                "chunk_id": str(chunk.id),
                "sequence_no": chunk.sequence_no,
                "state": "queued",
            },
            correlation_id=self.correlation_id,
        )
        return chunk, outbox

    async def finish(self, session_id: UUID) -> TranscriptionSession:
        transcription_session = await self.get_session(session_id, for_update=True)
        if transcription_session.state in {"completed", "failed", "cancelled"}:
            return transcription_session
        now = utc_now()
        transcription_session.finished_upload_at = now
        transcription_session.state = "processing"
        transcription_session.updated_at = now
        transcription_session.server_version += 1
        prepared_chunks = list(
            await self.session.scalars(
                select(AudioChunk).where(
                    AudioChunk.owner_id == self.owner_id,
                    AudioChunk.session_id == session_id,
                    AudioChunk.state == "prepared",
                )
            )
        )
        for chunk in prepared_chunks:
            chunk.state = "cancelled"
            chunk.terminal_at = now
            chunk.updated_at = now
            chunk.server_version += 1
            await enqueue_audio_cleanup(self.session, chunk, "session_finished_unconfirmed")
        await self.session.flush()
        await self.refresh_counts(transcription_session)
        if transcription_session.accepted_chunks == 0:
            transcription_session.state = "completed"
            transcription_session.terminal_at = now
        elif await self.pending_count(session_id) == 0:
            self._set_terminal_state(transcription_session, now)
        await add_realtime_event(
            self.session,
            owner_id=self.owner_id,
            event_type=f"transcription.session.{transcription_session.state}",
            payload=self.session_read(transcription_session).model_dump(mode="json"),
            correlation_id=self.correlation_id,
        )
        return transcription_session

    async def cancel(self, session_id: UUID) -> tuple[TranscriptionSession, int]:
        transcription_session = await self.get_session(session_id, for_update=True)
        if transcription_session.state == "cancelled":
            return transcription_session, 0
        if transcription_session.state in {"completed", "failed"}:
            raise AppError(
                "SESSION_ALREADY_TERMINAL",
                "A completed or failed session cannot be cancelled",
                status_code=409,
            )
        now = utc_now()
        transcription_session.state = "cancelled"
        transcription_session.terminal_at = now
        transcription_session.updated_at = now
        transcription_session.server_version += 1
        chunks = list(
            await self.session.scalars(
                select(AudioChunk).where(
                    AudioChunk.owner_id == self.owner_id,
                    AudioChunk.session_id == session_id,
                )
            )
        )
        cleanup_queued = 0
        for chunk in chunks:
            if chunk.state not in TERMINAL_CHUNK_STATES:
                chunk.state = "cancelled"
                chunk.terminal_at = now
                chunk.updated_at = now
                chunk.server_version += 1
            chunk.processing_event_id = None
            chunk.processing_token = None
            chunk.processing_lease_until = None
            cleanup_queued += int(
                await enqueue_audio_cleanup(self.session, chunk, "session_cancelled")
            )
        if chunks:
            await self.session.execute(
                update(TranscriptionAttempt)
                .where(
                    TranscriptionAttempt.chunk_id.in_([chunk.id for chunk in chunks]),
                    TranscriptionAttempt.state == "processing",
                )
                .values(state="cancelled", completed_at=now)
                .execution_options(synchronize_session=False)
            )
        await self.session.flush()
        await self.refresh_counts(transcription_session)
        await add_realtime_event(
            self.session,
            owner_id=self.owner_id,
            event_type="transcription.session.cancelled",
            payload=self.session_read(transcription_session).model_dump(mode="json"),
            correlation_id=self.correlation_id,
        )
        return transcription_session, cleanup_queued

    async def prepare_retry_upload(
        self, session_id: UUID, chunk_id: UUID
    ) -> tuple[AudioChunk, PresignedUpload]:
        transcription_session = await self.get_session(session_id)
        chunk = await self._get_chunk(session_id, chunk_id)
        if chunk.state != "prepared" or transcription_session.state != "accepting":
            raise AppError(
                "CHUNK_NOT_AWAITING_REUPLOAD",
                "The chunk is not awaiting a retry upload",
                status_code=409,
                details={"chunk_state": chunk.state, "session_state": transcription_session.state},
            )
        upload = await self.storage.prepare_upload(
            chunk.object_key,
            content_type=chunk.content_type,
            expires_in=self.settings.upload_url_ttl_seconds,
            metadata={
                "session-id": str(session_id),
                "chunk-id": str(chunk.id),
                "owner-id": str(self.owner_id),
                "generation": str(chunk.generation),
            },
        )
        return chunk, upload

    async def results(self, session_id: UUID) -> list[Utterance]:
        await self.get_session(session_id)
        rows = await self.session.scalars(
            select(Utterance)
            .where(
                Utterance.owner_id == self.owner_id,
                Utterance.transcription_session_id == session_id,
                Utterance.deleted_at.is_(None),
            )
            .order_by(Utterance.started_at, Utterance.sequence_no, Utterance.id)
        )
        return list(rows)

    async def _chunk_counts(self, session_id: UUID) -> dict[str, int]:
        counts = await self.session.execute(
            select(
                func.sum(case((AudioChunk.uploaded_at.is_not(None), 1), else_=0)),
                func.sum(case((AudioChunk.state == "completed", 1), else_=0)),
                func.sum(case((AudioChunk.state == "failed", 1), else_=0)),
                func.sum(case((AudioChunk.state == "empty", 1), else_=0)),
            ).where(
                AudioChunk.owner_id == self.owner_id,
                AudioChunk.session_id == session_id,
            )
        )
        accepted, completed, failed, empty = counts.one()
        return {
            "accepted_chunks": int(accepted or 0),
            "completed_chunks": int(completed or 0),
            "failed_chunks": int(failed or 0),
            "empty_chunks": int(empty or 0),
        }

    async def refresh_counts(self, transcription_session: TranscriptionSession) -> None:
        for name, count in (await self._chunk_counts(transcription_session.id)).items():
            setattr(transcription_session, name, count)

    async def pending_count(self, session_id: UUID) -> int:
        count = await self.session.scalar(
            select(func.count(AudioChunk.id)).where(
                AudioChunk.owner_id == self.owner_id,
                AudioChunk.session_id == session_id,
                AudioChunk.state.not_in(TERMINAL_CHUNK_STATES | {"empty"}),
                AudioChunk.state != "prepared",
            )
        )
        return int(count or 0)

    async def session_read_async(self, transcription_session: TranscriptionSession) -> SessionRead:
        # A status GET must not write cached aggregate values back on commit:
        # a worker may have completed another chunk after this read.
        counts = await self._chunk_counts(transcription_session.id)
        pending = await self.pending_count(transcription_session.id)
        return self.session_read(transcription_session, pending).model_copy(update=counts)

    @staticmethod
    def session_read(transcription_session: TranscriptionSession, pending: int = 0) -> SessionRead:
        return SessionRead(
            id=transcription_session.id,
            dialog_id=transcription_session.dialog_id,
            kind=transcription_session.kind,
            task_type=transcription_session.task_type,
            language=transcription_session.language,
            state=transcription_session.state,
            server_version=transcription_session.server_version,
            accepted_chunks=transcription_session.accepted_chunks,
            completed_chunks=transcription_session.completed_chunks,
            failed_chunks=transcription_session.failed_chunks,
            empty_chunks=transcription_session.empty_chunks,
            pending_chunks=pending,
            created_at=transcription_session.created_at,
            updated_at=transcription_session.updated_at,
            finished_upload_at=transcription_session.finished_upload_at,
            terminal_at=transcription_session.terminal_at,
        )

    async def _get_chunk(
        self,
        session_id: UUID,
        chunk_id: UUID,
        *,
        for_update: bool = False,
    ) -> AudioChunk:
        statement = select(AudioChunk).where(
            AudioChunk.id == chunk_id,
            AudioChunk.session_id == session_id,
            AudioChunk.owner_id == self.owner_id,
        )
        if for_update:
            statement = statement.with_for_update().execution_options(populate_existing=True)
        chunk = await self.session.scalar(statement)
        if chunk is None:
            raise not_found("Audio chunk")
        return chunk

    async def _require_audio_quota(self, incoming_bytes: int) -> None:
        await UsageService(
            self.session,
            self.settings,
            self.owner_id,
        ).require_audio_capacity(incoming_bytes)

    @staticmethod
    def _chunk_prepare_mismatched_fields(
        chunk: AudioChunk,
        data: ChunkPrepare,
    ) -> list[str]:
        comparisons = {
            "source": chunk.source == data.source,
            "device_name": chunk.device_name == data.device_name,
            "audio_started_at": as_utc(chunk.audio_started_at) == data.audio_started_at,
            "audio_ended_at": as_utc(chunk.audio_ended_at) == data.audio_ended_at,
            "speaker_id": chunk.speaker_id == data.speaker_id,
            "local_cluster_id": chunk.local_cluster_id == data.local_cluster_id,
            "codec": chunk.codec == data.codec,
            "content_type": chunk.content_type == data.content_type,
            "sample_rate": chunk.sample_rate == data.sample_rate,
            "channels": chunk.channels == data.channels,
        }
        return [name for name, matches in comparisons.items() if not matches]

    def _object_key(
        self,
        session_id: UUID,
        chunk_id: UUID,
        codec: str,
        *,
        generation: int,
    ) -> str:
        return f"audio/{self.owner_id}/{session_id}/{chunk_id}/g{generation}.{codec}"

    @staticmethod
    def _set_terminal_state(transcription_session: TranscriptionSession, now: Any) -> None:
        transcription_session.state = (
            "failed"
            if transcription_session.failed_chunks > 0
            and transcription_session.completed_chunks == 0
            and transcription_session.empty_chunks == 0
            else "completed"
        )
        transcription_session.terminal_at = now
