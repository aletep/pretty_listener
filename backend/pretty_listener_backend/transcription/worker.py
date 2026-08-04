from __future__ import annotations

import asyncio
import hashlib
import time
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from pretty_listener_backend.db.base import as_utc, utc_now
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
from pretty_listener_backend.logging import get_logger
from pretty_listener_backend.providers import ProviderRequest, ProviderResult, ProviderRouter
from pretty_listener_backend.settings import AppSettings
from pretty_listener_backend.storage import ObjectStorage

from .service import TranscriptionService

CONSUMER_NAME = "transcription-worker-v1"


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
        payload = envelope.payload
        early = await self._claim(envelope)
        if early is not None:
            return early

        try:
            audio = await self.storage.read(payload.object_key)
            if hashlib.sha256(audio).hexdigest() != payload.sha256:
                raise ValueError("audio sha256 no longer matches accepted metadata")
        except Exception as exc:
            return await self._mark_final_failure(
                envelope,
                error_class=type(exc).__name__,
                error_message="Audio object could not be read or verified",
            )

        async with self.session_factory() as session:
            transcription_session, chunk = await self._load_work(session, envelope)
            if transcription_session is None or chunk is None:
                return WorkerOutcome(envelope.event_id, payload.chunk_id, "ignored", duplicate=True)
            candidates = await self.router.candidates(
                session,
                chunk_id=chunk.id,
                codec=chunk.codec,
                language=transcription_session.language,
                task_type=transcription_session.task_type,
            )

        last_error: Exception | None = None
        attempt_no = 0
        for candidate in candidates:
            for _ in range(candidate.max_attempts):
                attempt_no += 1
                attempt_id = await self._start_attempt(
                    envelope,
                    candidate.config_id,
                    candidate.name,
                    candidate.model,
                    attempt_no,
                )
                request = ProviderRequest(
                    chunk_id=payload.chunk_id,
                    sequence_no=payload.sequence_no,
                    audio_bytes=audio,
                    codec=payload.codec,
                    sample_rate=payload.sample_rate,
                    channels=payload.channels,
                    language=transcription_session.language,
                    task_type=transcription_session.task_type,
                    content_type=chunk.content_type,
                )
                started = time.perf_counter()
                try:
                    async with asyncio.timeout(candidate.timeout_seconds):
                        result = await candidate.provider.transcribe(request)
                except Exception as exc:
                    last_error = exc
                    await self._fail_attempt(
                        envelope,
                        attempt_id,
                        type(exc).__name__,
                        str(exc),
                        round((time.perf_counter() - started) * 1000),
                    )
                    continue
                return await self._persist_result(
                    envelope,
                    attempt_id,
                    candidate.name,
                    candidate.model,
                    result,
                    round((time.perf_counter() - started) * 1000),
                )

        return await self._mark_final_failure(
            envelope,
            error_class=type(last_error).__name__ if last_error else "NoHealthyProvider",
            error_message=str(last_error)[:500] if last_error else "No healthy provider route",
        )

    async def _claim(self, envelope: EventEnvelope[ChunkQueuedPayload]) -> WorkerOutcome | None:
        payload = envelope.payload
        async with self.session_factory() as session:
            processed = await session.scalar(
                select(ProcessedEvent).where(
                    ProcessedEvent.consumer == CONSUMER_NAME,
                    ProcessedEvent.event_id == envelope.event_id,
                )
            )
            if processed is not None:
                return WorkerOutcome(
                    envelope.event_id,
                    payload.chunk_id,
                    str(processed.result.get("state", "duplicate")),
                    UUID(str(processed.result["utterance_id"]))
                    if processed.result.get("utterance_id")
                    else None,
                    duplicate=True,
                )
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
            if chunk.state in {"completed", "failed", "cancelled", "empty"} or existing is not None:
                state = chunk.state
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
            chunk.state = "processing"
            chunk.updated_at = utc_now()
            chunk.server_version += 1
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
        return None

    async def _load_work(
        self,
        session: AsyncSession,
        envelope: EventEnvelope[ChunkQueuedPayload],
    ) -> tuple[TranscriptionSession | None, AudioChunk | None]:
        payload = envelope.payload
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

    async def _start_attempt(
        self,
        envelope: EventEnvelope[ChunkQueuedPayload],
        config_id: UUID | None,
        provider_name: str,
        model: str | None,
        attempt_no: int,
    ) -> UUID:
        async with self.session_factory() as session:
            chunk = await session.scalar(
                select(AudioChunk).where(
                    AudioChunk.id == envelope.payload.chunk_id,
                    AudioChunk.owner_id == envelope.owner_id,
                )
            )
            if chunk is None:
                raise RuntimeError("Chunk disappeared before provider attempt")
            chunk.state = "processing"
            chunk.updated_at = utc_now()
            attempt = TranscriptionAttempt(
                owner_id=envelope.owner_id,
                chunk_id=chunk.id,
                generation=chunk.generation,
                attempt_no=attempt_no,
                provider_config_id=config_id,
                provider_name=provider_name,
                model=model,
                state="processing",
            )
            session.add(attempt)
            await session.commit()
            return attempt.id

    async def _fail_attempt(
        self,
        envelope: EventEnvelope[ChunkQueuedPayload],
        attempt_id: UUID,
        error_class: str,
        error_message: str,
        latency_ms: int,
    ) -> None:
        async with self.session_factory() as session:
            attempt = await session.get(TranscriptionAttempt, attempt_id)
            chunk = await session.scalar(
                select(AudioChunk).where(
                    AudioChunk.id == envelope.payload.chunk_id,
                    AudioChunk.owner_id == envelope.owner_id,
                )
            )
            if attempt is not None:
                attempt.state = "failed"
                attempt.error_class = error_class[:255]
                attempt.error_message = error_message[:1000]
                attempt.latency_ms = latency_ms
                attempt.completed_at = utc_now()
            if chunk is not None and chunk.state not in {"cancelled", "completed"}:
                chunk.state = "retrying"
                chunk.updated_at = utc_now()
                chunk.server_version += 1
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

    async def _persist_result(
        self,
        envelope: EventEnvelope[ChunkQueuedPayload],
        attempt_id: UUID,
        provider_name: str,
        model: str | None,
        result: ProviderResult,
        latency_ms: int,
    ) -> WorkerOutcome:
        payload = envelope.payload
        async with self.session_factory() as session:
            transcription_session, chunk = await self._load_work(session, envelope)
            if transcription_session is None or chunk is None or chunk.state == "cancelled":
                await self._record_processed(session, envelope, "cancelled")
                await session.commit()
                return WorkerOutcome(envelope.event_id, payload.chunk_id, "cancelled")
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
            await self._record_processed(
                session,
                envelope,
                state,
                utterance.id if utterance is not None else None,
            )
            await session.commit()
        await self.storage.delete(payload.object_key)
        return WorkerOutcome(
            envelope.event_id,
            payload.chunk_id,
            state,
            utterance.id if utterance is not None else None,
        )

    async def _mark_final_failure(
        self,
        envelope: EventEnvelope[ChunkQueuedPayload],
        *,
        error_class: str,
        error_message: str,
    ) -> WorkerOutcome:
        payload = envelope.payload
        async with self.session_factory() as session:
            transcription_session, chunk = await self._load_work(session, envelope)
            if transcription_session is None or chunk is None:
                await self._record_processed(session, envelope, "ignored")
                await session.commit()
                return WorkerOutcome(envelope.event_id, payload.chunk_id, "ignored")
            if chunk.state != "cancelled":
                now = utc_now()
                chunk.state = "failed"
                chunk.terminal_at = now
                chunk.updated_at = now
                chunk.server_version += 1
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
            await self._record_processed(session, envelope, chunk.state)
            await session.commit()
        await self.storage.delete(payload.object_key)
        get_logger(chunk_id=str(payload.chunk_id), session_id=str(payload.session_id)).warning(
            "transcription_chunk_failed",
            error_class=error_class,
            error_message=error_message[:500],
        )
        return WorkerOutcome(envelope.event_id, payload.chunk_id, "failed")

    @staticmethod
    async def _record_processed(
        session: AsyncSession,
        envelope: EventEnvelope[ChunkQueuedPayload],
        state: str,
        utterance_id: UUID | None = None,
    ) -> None:
        existing = await session.scalar(
            select(ProcessedEvent.id).where(
                ProcessedEvent.consumer == CONSUMER_NAME,
                ProcessedEvent.event_id == envelope.event_id,
            )
        )
        if existing is None:
            session.add(
                ProcessedEvent(
                    consumer=CONSUMER_NAME,
                    event_id=envelope.event_id,
                    result={
                        "state": state,
                        "utterance_id": str(utterance_id) if utterance_id else None,
                    },
                )
            )
