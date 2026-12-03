from __future__ import annotations

import asyncio
import hashlib
import time
from dataclasses import dataclass
from datetime import timedelta
from typing import Any, cast
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy import func, or_, select, update
from sqlalchemy.dialects.postgresql import insert as postgresql_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.engine import CursorResult
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from pretty_listener_backend.cleanup import enqueue_audio_cleanup
from pretty_listener_backend.db.base import as_utc, utc_now
from pretty_listener_backend.db.locking import lock_owner
from pretty_listener_backend.db.models import (
    AudioChunk,
    ProcessedEvent,
    Speaker,
    TranscriptionAttempt,
    TranscriptionSession,
    UsageLedger,
    Utterance,
)
from pretty_listener_backend.domain.schemas import UtteranceCreate, UtteranceRead
from pretty_listener_backend.domain.service import DomainService
from pretty_listener_backend.events.contracts import ChunkQueuedPayload, EventEnvelope
from pretty_listener_backend.events.outbox import add_realtime_event
from pretty_listener_backend.ids import new_uuid7
from pretty_listener_backend.logging import get_logger
from pretty_listener_backend.providers import ProviderRequest, ProviderResult, ProviderRouter
from pretty_listener_backend.providers.router import ProviderCandidate
from pretty_listener_backend.settings import AppSettings
from pretty_listener_backend.storage import ObjectStorage

from .service import TranscriptionService

CONSUMER_NAME = "transcription-worker-v1"
TERMINAL_STATES = {"completed", "failed", "cancelled", "empty"}


@dataclass(frozen=True)
class WorkerOutcome:
    event_id: UUID
    chunk_id: UUID
    state: str
    utterance_id: UUID | None = None
    duplicate: bool = False


class TranscriptionWorker:
    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        settings: AppSettings,
        storage: ObjectStorage,
        router: ProviderRouter | None = None,
    ) -> None:
        self.session_factory = session_factory
        self.settings = settings
        self.storage = storage
        self.router = router or ProviderRouter(settings)

    async def process(self, raw_event: dict[str, Any]) -> WorkerOutcome:
        envelope = EventEnvelope[ChunkQueuedPayload].model_validate(raw_event)
        claimed = await self._claim(envelope)
        if isinstance(claimed, WorkerOutcome):
            return claimed
        token = claimed

        try:
            audio = await self.storage.read(envelope.payload.object_key)
            if hashlib.sha256(audio).hexdigest() != envelope.payload.sha256:
                raise ValueError("audio sha256 no longer matches accepted metadata")
        except Exception as exc:
            return await self._mark_final_failure(
                envelope,
                token,
                error_class=type(exc).__name__,
                error_message="Audio object could not be read or verified",
            )

        async with self.session_factory() as session:
            transcription_session, chunk = await self._load_owned_work(session, envelope, token)
            if transcription_session is None or chunk is None:
                await session.rollback()
                return await self._await_terminal(envelope)
            candidates = await self.router.candidates(
                session,
                chunk_id=chunk.id,
                codec=chunk.codec,
                language=transcription_session.language,
                task_type=transcription_session.task_type,
            )

        last_error: Exception | None = None
        for candidate in candidates:
            used = await self._provider_attempt_count(envelope, candidate)
            for _ in range(max(0, candidate.max_attempts - used)):
                attempt_id = await self._start_attempt(envelope, token, candidate)
                if attempt_id is None:
                    return await self._await_terminal(envelope)
                request = ProviderRequest(
                    chunk_id=envelope.payload.chunk_id,
                    sequence_no=envelope.payload.sequence_no,
                    audio_bytes=audio,
                    codec=envelope.payload.codec,
                    sample_rate=envelope.payload.sample_rate,
                    channels=envelope.payload.channels,
                    language=transcription_session.language,
                    task_type=transcription_session.task_type,
                    content_type=chunk.content_type,
                )
                started = time.perf_counter()
                try:
                    async with asyncio.timeout(candidate.timeout_seconds):
                        result = await candidate.provider.transcribe(request)
                except Exception as exc:
                    invalid_result = isinstance(exc, ValidationError)
                    public_message = (
                        "The provider result does not satisfy the transcription contract"
                        if invalid_result
                        else str(exc)
                    )
                    last_error = RuntimeError(public_message) if invalid_result else exc
                    still_owned = await self._fail_attempt(
                        envelope,
                        token,
                        attempt_id,
                        type(exc).__name__,
                        public_message,
                        round((time.perf_counter() - started) * 1000),
                    )
                    if not still_owned:
                        return await self._await_terminal(envelope)
                    continue
                latency_ms = round((time.perf_counter() - started) * 1000)
                try:
                    return await self._persist_result(
                        envelope,
                        token,
                        attempt_id,
                        candidate.name,
                        candidate.model,
                        result,
                        latency_ms,
                    )
                except ValidationError as exc:
                    # Provider output is untrusted. A response which cannot fit
                    # the persisted domain contract is a terminal provider
                    # failure, not a malformed Kafka event. Mark it explicitly so
                    # the chunk and retained audio are not stranded after a DLQ
                    # commit by the outer consumer.
                    last_error = RuntimeError(
                        "The provider result does not satisfy the transcription contract"
                    )
                    still_owned = await self._fail_attempt(
                        envelope,
                        token,
                        attempt_id,
                        type(exc).__name__,
                        "The provider result does not satisfy the transcription contract",
                        latency_ms,
                    )
                    if not still_owned:
                        return await self._await_terminal(envelope)
                    continue

        return await self._mark_final_failure(
            envelope,
            token,
            error_class=type(last_error).__name__ if last_error else "NoHealthyProvider",
            error_message=str(last_error)[:500] if last_error else "No healthy provider route",
        )

    async def _claim(self, envelope: EventEnvelope[ChunkQueuedPayload]) -> UUID | WorkerOutcome:
        deadline = time.monotonic() + self.settings.worker_claim_wait_seconds
        while True:
            try:
                result = await self._try_claim(envelope)
            except OperationalError:
                result = None
            if result is not None:
                return result
            if time.monotonic() >= deadline:
                raise RuntimeError("Timed out waiting for the active chunk processing lease")
            await asyncio.sleep(self.settings.worker_claim_poll_seconds)

    async def _try_claim(
        self, envelope: EventEnvelope[ChunkQueuedPayload]
    ) -> UUID | WorkerOutcome | None:
        payload = envelope.payload
        async with self.session_factory() as session:
            processed = await self._processed_outcome(session, envelope)
            if processed is not None:
                return processed
            transcription_session, chunk = await self._load_work(session, envelope)
            if transcription_session is None or chunk is None:
                await self._record_processed(session, envelope, "ignored")
                await session.commit()
                return WorkerOutcome(envelope.event_id, payload.chunk_id, "ignored", duplicate=True)
            existing = await session.scalar(
                select(Utterance).where(
                    Utterance.owner_id == envelope.owner_id,
                    Utterance.audio_chunk_id == payload.chunk_id,
                )
            )
            if chunk.state in TERMINAL_STATES or existing is not None:
                state = chunk.state
                if chunk.state in TERMINAL_STATES:
                    await enqueue_audio_cleanup(session, chunk, f"chunk_{chunk.state}")
                await self._record_processed(
                    session,
                    envelope,
                    state,
                    existing.id if existing is not None else None,
                )
                await session.commit()
                return WorkerOutcome(
                    envelope.event_id,
                    payload.chunk_id,
                    state,
                    existing.id if existing is not None else None,
                    duplicate=True,
                )

            now = utc_now()
            token = new_uuid7()
            claimed = await session.execute(
                update(AudioChunk)
                .where(
                    AudioChunk.id == payload.chunk_id,
                    AudioChunk.owner_id == envelope.owner_id,
                    AudioChunk.session_id == payload.session_id,
                    AudioChunk.generation == payload.generation,
                    AudioChunk.state.not_in(TERMINAL_STATES),
                    or_(
                        AudioChunk.processing_lease_until.is_(None),
                        AudioChunk.processing_lease_until < now,
                    ),
                )
                .values(
                    state="processing",
                    processing_event_id=envelope.event_id,
                    processing_token=token,
                    processing_lease_until=now
                    + timedelta(seconds=self.settings.worker_claim_lease_seconds),
                    updated_at=now,
                    server_version=AudioChunk.server_version + 1,
                )
                .execution_options(synchronize_session=False)
            )
            if cast(CursorResult[Any], claimed).rowcount != 1:
                await session.rollback()
                return None
            await session.execute(
                update(TranscriptionAttempt)
                .where(
                    TranscriptionAttempt.chunk_id == payload.chunk_id,
                    TranscriptionAttempt.generation == payload.generation,
                    TranscriptionAttempt.state == "processing",
                )
                .values(
                    state="failed",
                    error_class="WorkerLeaseExpired",
                    error_message="The previous worker lease expired before completion",
                    completed_at=now,
                )
                .execution_options(synchronize_session=False)
            )
            await add_realtime_event(
                session,
                owner_id=envelope.owner_id,
                event_type="transcription.chunk.processing",
                payload={
                    "session_id": str(payload.session_id),
                    "chunk_id": str(payload.chunk_id),
                    "sequence_no": payload.sequence_no,
                    "state": "processing",
                },
                correlation_id=envelope.correlation_id,
            )
            await session.commit()
            return token

    async def _load_work(
        self,
        session: AsyncSession,
        envelope: EventEnvelope[ChunkQueuedPayload],
    ) -> tuple[TranscriptionSession | None, AudioChunk | None]:
        payload = envelope.payload
        await lock_owner(session, envelope.owner_id)
        transcription_session = await session.scalar(
            select(TranscriptionSession).where(
                TranscriptionSession.id == payload.session_id,
                TranscriptionSession.owner_id == envelope.owner_id,
            )
        )
        chunk = await session.scalar(
            select(AudioChunk).where(
                AudioChunk.id == payload.chunk_id,
                AudioChunk.session_id == payload.session_id,
                AudioChunk.owner_id == envelope.owner_id,
                AudioChunk.generation == payload.generation,
            )
        )
        if chunk is not None and (
            chunk.object_key != payload.object_key
            or chunk.sha256 != payload.sha256
            or chunk.sequence_no != payload.sequence_no
        ):
            return None, None
        return transcription_session, chunk

    async def _load_owned_work(
        self,
        session: AsyncSession,
        envelope: EventEnvelope[ChunkQueuedPayload],
        token: UUID,
    ) -> tuple[TranscriptionSession | None, AudioChunk | None]:
        transcription_session, chunk = await self._load_work(session, envelope)
        if (
            chunk is None
            or chunk.processing_event_id != envelope.event_id
            or chunk.processing_token != token
            or chunk.state in TERMINAL_STATES
        ):
            return None, None
        return transcription_session, chunk

    async def _provider_attempt_count(
        self,
        envelope: EventEnvelope[ChunkQueuedPayload],
        candidate: ProviderCandidate,
    ) -> int:
        async with self.session_factory() as session:
            config_filter = (
                TranscriptionAttempt.provider_config_id.is_(None)
                if candidate.config_id is None
                else TranscriptionAttempt.provider_config_id == candidate.config_id
            )
            value = await session.scalar(
                select(func.count(TranscriptionAttempt.id)).where(
                    TranscriptionAttempt.chunk_id == envelope.payload.chunk_id,
                    TranscriptionAttempt.generation == envelope.payload.generation,
                    TranscriptionAttempt.provider_name == candidate.name,
                    config_filter,
                )
            )
            return int(value or 0)

    async def _start_attempt(
        self,
        envelope: EventEnvelope[ChunkQueuedPayload],
        token: UUID,
        candidate: ProviderCandidate,
    ) -> UUID | None:
        async with self.session_factory() as session:
            transcription_session, chunk = await self._load_owned_work(session, envelope, token)
            if transcription_session is None or chunk is None:
                return None
            maximum = await session.scalar(
                select(func.max(TranscriptionAttempt.attempt_no)).where(
                    TranscriptionAttempt.chunk_id == chunk.id,
                    TranscriptionAttempt.generation == chunk.generation,
                )
            )
            now = utc_now()
            chunk.state = "processing"
            chunk.updated_at = now
            chunk.processing_lease_until = now + timedelta(
                seconds=max(
                    self.settings.worker_claim_lease_seconds,
                    round(candidate.timeout_seconds) + self.settings.worker_claim_grace_seconds,
                )
            )
            attempt = TranscriptionAttempt(
                owner_id=envelope.owner_id,
                chunk_id=chunk.id,
                generation=chunk.generation,
                attempt_no=int(maximum or 0) + 1,
                provider_config_id=candidate.config_id,
                provider_name=candidate.name,
                model=candidate.model,
                state="processing",
            )
            session.add(attempt)
            await session.commit()
            return attempt.id

    async def _fail_attempt(
        self,
        envelope: EventEnvelope[ChunkQueuedPayload],
        token: UUID,
        attempt_id: UUID,
        error_class: str,
        error_message: str,
        latency_ms: int,
    ) -> bool:
        async with self.session_factory() as session:
            transcription_session, chunk = await self._load_owned_work(session, envelope, token)
            if transcription_session is None or chunk is None:
                return False
            attempt = await session.get(TranscriptionAttempt, attempt_id)
            if attempt is not None:
                attempt.state = "failed"
                attempt.error_class = error_class[:255]
                attempt.error_message = error_message[:1000]
                attempt.latency_ms = latency_ms
                attempt.completed_at = utc_now()
            now = utc_now()
            chunk.state = "retrying"
            chunk.updated_at = now
            chunk.server_version += 1
            chunk.processing_lease_until = now + timedelta(
                seconds=self.settings.worker_claim_lease_seconds
            )
            await add_realtime_event(
                session,
                owner_id=envelope.owner_id,
                event_type="transcription.chunk.retrying",
                payload={
                    "session_id": str(envelope.payload.session_id),
                    "chunk_id": str(envelope.payload.chunk_id),
                    "sequence_no": envelope.payload.sequence_no,
                    "state": "retrying",
                    "error_class": error_class[:255],
                },
                correlation_id=envelope.correlation_id,
            )
            await session.commit()
            return True

    async def _persist_result(
        self,
        envelope: EventEnvelope[ChunkQueuedPayload],
        token: UUID,
        attempt_id: UUID,
        provider_name: str,
        model: str | None,
        result: ProviderResult,
        latency_ms: int,
    ) -> WorkerOutcome:
        payload = envelope.payload
        async with self.session_factory() as session:
            transcription_session, chunk = await self._load_owned_work(session, envelope, token)
            if transcription_session is None or chunk is None:
                await session.rollback()
                return await self._await_terminal(envelope)
            existing = await session.scalar(
                select(Utterance).where(
                    Utterance.owner_id == envelope.owner_id,
                    Utterance.audio_chunk_id == chunk.id,
                )
            )
            utterance = existing
            state = "empty" if not result.text.strip() else "completed"
            if utterance is None and state == "completed":
                speaker_id = chunk.speaker_id
                if speaker_id is not None:
                    active_speaker = await session.scalar(
                        select(Speaker.id).where(
                            Speaker.id == speaker_id,
                            Speaker.owner_id == envelope.owner_id,
                            Speaker.deleted_at.is_(None),
                        )
                    )
                    if active_speaker is None:
                        speaker_id = None
                domain = DomainService(
                    session,
                    self.settings,
                    envelope.owner_id,
                    envelope.correlation_id,
                )
                utterance = await domain.create_utterance(
                    transcription_session.dialog_id,
                    UtteranceCreate(
                        source=chunk.source,
                        sequence_no=chunk.sequence_no,
                        device_name=chunk.device_name,
                        speaker_id=speaker_id,
                        started_at=as_utc(payload.audio_started_at),
                        ended_at=as_utc(payload.audio_ended_at),
                        recognized_at=utc_now(),
                        language=result.language,
                        language_probability=result.confidence,
                        text=result.text.strip(),
                    ),
                    transcription_session_id=transcription_session.id,
                    audio_chunk_id=chunk.id,
                )
            now = utc_now()
            chunk.state = state
            chunk.terminal_at = now
            chunk.updated_at = now
            chunk.server_version += 1
            self._release_claim(chunk)
            attempt = await session.get(TranscriptionAttempt, attempt_id)
            if attempt is not None:
                attempt.state = "completed"
                attempt.latency_ms = latency_ms
                attempt.provider_request_id = result.provider_request_id
                attempt.usage = result.usage
                attempt.completed_at = now
            session.add(
                UsageLedger(
                    owner_id=envelope.owner_id,
                    transcription_session_id=transcription_session.id,
                    provider_name=provider_name,
                    model=model,
                    seconds=max(
                        0,
                        (chunk.audio_ended_at - chunk.audio_started_at).total_seconds(),
                    ),
                    requests=1,
                    input_bytes=chunk.size_bytes or 0,
                )
            )
            await session.flush()
            transcription = TranscriptionService(
                session,
                self.settings,
                self.storage,
                envelope.owner_id,
                envelope.correlation_id,
            )
            await transcription.refresh_counts(transcription_session)
            if (
                transcription_session.finished_upload_at
                and await transcription.pending_count(transcription_session.id) == 0
            ):
                transcription._set_terminal_state(transcription_session, now)
            result_payload: dict[str, Any] = {
                "session_id": str(transcription_session.id),
                "chunk_id": str(chunk.id),
                "sequence_no": chunk.sequence_no,
                "state": state,
            }
            if utterance is not None:
                result_payload["utterance"] = UtteranceRead.model_validate(utterance).model_dump(
                    mode="json"
                )
            await add_realtime_event(
                session,
                owner_id=envelope.owner_id,
                event_type=f"transcription.chunk.{state}",
                payload=result_payload,
                correlation_id=envelope.correlation_id,
            )
            await enqueue_audio_cleanup(session, chunk, f"chunk_{state}")
            await self._record_processed(
                session,
                envelope,
                state,
                utterance.id if utterance is not None else None,
            )
            await session.commit()
            return WorkerOutcome(
                envelope.event_id,
                payload.chunk_id,
                state,
                utterance.id if utterance is not None else None,
            )

    async def _mark_final_failure(
        self,
        envelope: EventEnvelope[ChunkQueuedPayload],
        token: UUID,
        *,
        error_class: str,
        error_message: str,
    ) -> WorkerOutcome:
        payload = envelope.payload
        async with self.session_factory() as session:
            transcription_session, chunk = await self._load_owned_work(session, envelope, token)
            if transcription_session is None or chunk is None:
                await session.rollback()
                return await self._await_terminal(envelope)
            now = utc_now()
            chunk.state = "failed"
            chunk.terminal_at = now
            chunk.updated_at = now
            chunk.server_version += 1
            self._release_claim(chunk)
            transcription = TranscriptionService(
                session,
                self.settings,
                self.storage,
                envelope.owner_id,
                envelope.correlation_id,
            )
            await session.flush()
            await transcription.refresh_counts(transcription_session)
            if (
                transcription_session.finished_upload_at
                and await transcription.pending_count(transcription_session.id) == 0
            ):
                transcription._set_terminal_state(transcription_session, now)
            await add_realtime_event(
                session,
                owner_id=envelope.owner_id,
                event_type="transcription.chunk.failed",
                payload={
                    "session_id": str(payload.session_id),
                    "chunk_id": str(payload.chunk_id),
                    "sequence_no": payload.sequence_no,
                    "state": "failed",
                    "error_class": error_class[:255],
                },
                correlation_id=envelope.correlation_id,
            )
            await enqueue_audio_cleanup(session, chunk, "chunk_failed")
            await self._record_processed(session, envelope, "failed")
            await session.commit()
        get_logger(chunk_id=str(payload.chunk_id), session_id=str(payload.session_id)).warning(
            "transcription_chunk_failed",
            error_class=error_class,
            error_message=error_message[:500],
        )
        return WorkerOutcome(envelope.event_id, payload.chunk_id, "failed")

    async def _await_terminal(self, envelope: EventEnvelope[ChunkQueuedPayload]) -> WorkerOutcome:
        deadline = time.monotonic() + self.settings.worker_claim_wait_seconds
        while time.monotonic() < deadline:
            async with self.session_factory() as session:
                processed = await self._processed_outcome(session, envelope)
                if processed is not None:
                    return processed
                _, chunk = await self._load_work(session, envelope)
                if chunk is None:
                    return WorkerOutcome(
                        envelope.event_id,
                        envelope.payload.chunk_id,
                        "ignored",
                        duplicate=True,
                    )
                if chunk.state in TERMINAL_STATES:
                    existing = await session.scalar(
                        select(Utterance).where(Utterance.audio_chunk_id == chunk.id)
                    )
                    await enqueue_audio_cleanup(session, chunk, f"chunk_{chunk.state}")
                    await self._record_processed(
                        session,
                        envelope,
                        chunk.state,
                        existing.id if existing else None,
                    )
                    await session.commit()
                    return WorkerOutcome(
                        envelope.event_id,
                        chunk.id,
                        chunk.state,
                        existing.id if existing else None,
                        duplicate=True,
                    )
            await asyncio.sleep(self.settings.worker_claim_poll_seconds)
        raise RuntimeError("Timed out waiting for the chunk's terminal result")

    async def _processed_outcome(
        self,
        session: AsyncSession,
        envelope: EventEnvelope[ChunkQueuedPayload],
    ) -> WorkerOutcome | None:
        processed = await session.scalar(
            select(ProcessedEvent).where(
                ProcessedEvent.consumer == CONSUMER_NAME,
                ProcessedEvent.event_id == envelope.event_id,
            )
        )
        if processed is None:
            return None
        return WorkerOutcome(
            envelope.event_id,
            envelope.payload.chunk_id,
            str(processed.result.get("state", "duplicate")),
            UUID(str(processed.result["utterance_id"]))
            if processed.result.get("utterance_id")
            else None,
            duplicate=True,
        )

    @staticmethod
    def _release_claim(chunk: AudioChunk) -> None:
        chunk.processing_event_id = None
        chunk.processing_token = None
        chunk.processing_lease_until = None

    @staticmethod
    async def _record_processed(
        session: AsyncSession,
        envelope: EventEnvelope[ChunkQueuedPayload],
        state: str,
        utterance_id: UUID | None = None,
    ) -> None:
        now = utc_now()
        values: dict[str, Any] = {
            "id": new_uuid7(),
            "consumer": CONSUMER_NAME,
            "event_id": envelope.event_id,
            "result": {
                "state": state,
                "utterance_id": str(utterance_id) if utterance_id else None,
            },
            "created_at": now,
            "updated_at": now,
        }
        dialect = session.get_bind().dialect.name
        if dialect == "postgresql":
            pg_statement = postgresql_insert(ProcessedEvent).values(**values)
            pg_statement = pg_statement.on_conflict_do_update(
                index_elements=["consumer", "event_id"],
                set_={"result": values["result"], "updated_at": now},
            )
            await session.execute(pg_statement)
            return
        if dialect == "sqlite":
            sqlite_statement = sqlite_insert(ProcessedEvent).values(**values)
            sqlite_statement = sqlite_statement.on_conflict_do_update(
                index_elements=["consumer", "event_id"],
                set_={"result": values["result"], "updated_at": now},
            )
            await session.execute(sqlite_statement)
            return
        existing = await session.scalar(
            select(ProcessedEvent).where(
                ProcessedEvent.consumer == CONSUMER_NAME,
                ProcessedEvent.event_id == envelope.event_id,
            )
        )
        if existing is None:
            session.add(ProcessedEvent(**values))
        else:
            existing.result = values["result"]
            existing.updated_at = now
