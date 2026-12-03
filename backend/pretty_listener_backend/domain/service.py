from __future__ import annotations

from datetime import datetime
from typing import Any, TypeVar
from uuid import UUID

from fastapi.encoders import jsonable_encoder
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from pretty_listener_backend.db.base import as_utc, utc_now
from pretty_listener_backend.db.locking import lock_owner
from pretty_listener_backend.db.models import (
    Dialog,
    DialogSummary,
    Speaker,
    SpeakerVoiceprint,
    Utterance,
)
from pretty_listener_backend.errors import AppError, not_found
from pretty_listener_backend.events.outbox import add_domain_change
from pretty_listener_backend.ids import new_uuid7
from pretty_listener_backend.settings import AppSettings

from .schemas import (
    DialogCreate,
    DialogPatch,
    DialogRead,
    SpeakerCreate,
    SpeakerPatch,
    SpeakerRead,
    SummaryCreate,
    SummaryRead,
    UtteranceCreate,
    UtteranceRead,
)

ModelT = TypeVar("ModelT")


class DomainService:
    def __init__(
        self,
        session: AsyncSession,
        settings: AppSettings,
        owner_id: UUID,
        correlation_id: str,
    ) -> None:
        self.session = session
        self.settings = settings
        self.owner_id = owner_id
        self.correlation_id = correlation_id

    async def get_dialog(self, dialog_id: UUID, *, include_deleted: bool = False) -> Dialog:
        query = select(Dialog).where(Dialog.id == dialog_id, Dialog.owner_id == self.owner_id)
        if not include_deleted:
            query = query.where(Dialog.deleted_at.is_(None))
        dialog = await self.session.scalar(query.execution_options(populate_existing=True))
        if dialog is None:
            raise not_found("Dialog")
        return dialog

    async def list_dialogs(self) -> list[Dialog]:
        rows = await self.session.scalars(
            select(Dialog)
            .where(Dialog.owner_id == self.owner_id, Dialog.deleted_at.is_(None))
            .order_by(Dialog.updated_at.desc(), Dialog.started_at.desc(), Dialog.id.desc())
        )
        return list(rows)

    async def create_dialog(self, data: DialogCreate) -> Dialog:
        await lock_owner(self.session, self.owner_id)
        if data.origin_device_id is not None:
            from pretty_listener_backend.db.models import Device

            device_id = await self.session.scalar(
                select(Device.id).where(
                    Device.id == data.origin_device_id,
                    Device.owner_id == self.owner_id,
                    Device.revoked_at.is_(None),
                )
            )
            if device_id is None:
                raise not_found("Origin device")
        entity_id = data.id or new_uuid7()
        existing = await self.session.scalar(
            select(Dialog).where(Dialog.id == entity_id, Dialog.owner_id == self.owner_id)
        )
        if existing is not None:
            expected = (data.title, data.origin_device_id, data.started_at)
            # SQLite drops timezone metadata even for timezone-aware columns.
            # Normalize the persisted value so an identical desktop retry is
            # idempotent on both SQLite and PostgreSQL.
            actual = (
                existing.title,
                existing.origin_device_id,
                as_utc(existing.started_at),
            )
            if expected == actual:
                return existing
            raise self._append_only_conflict("dialog", existing)
        await self._ensure_id_available(Dialog, entity_id)
        dialog = Dialog(
            id=entity_id,
            owner_id=self.owner_id,
            title=data.title,
            origin_device_id=data.origin_device_id,
            started_at=data.started_at,
        )
        self.session.add(dialog)
        await self.session.flush()
        await self._record("dialog", dialog, "upsert", DialogRead)
        return dialog

    async def update_dialog(self, dialog_id: UUID, data: DialogPatch) -> Dialog:
        await lock_owner(self.session, self.owner_id)
        dialog = await self.get_dialog(dialog_id)
        self._require_version(
            dialog.server_version, data.base_version, "dialog", DialogRead, dialog
        )
        dialog.title = data.title
        self._bump(dialog)
        await self.session.flush()
        await self._record("dialog", dialog, "upsert", DialogRead)
        return dialog

    async def delete_dialog(self, dialog_id: UUID, base_version: int | None = None) -> Dialog:
        await lock_owner(self.session, self.owner_id)
        dialog = await self.get_dialog(dialog_id, include_deleted=True)
        if dialog.deleted_at is not None:
            return dialog
        if base_version is not None:
            self._require_version(dialog.server_version, base_version, "dialog", DialogRead, dialog)
        dialog.deleted_at = utc_now()
        self._bump(dialog)
        await self.session.flush()
        await add_domain_change(
            self.session,
            self.settings,
            owner_id=self.owner_id,
            entity_type="dialog",
            entity_id=dialog.id,
            operation="delete",
            server_version=dialog.server_version,
            payload={"id": str(dialog.id), "deleted_at": dialog.deleted_at.isoformat()},
            correlation_id=self.correlation_id,
        )
        return dialog

    async def list_utterances(self, dialog_id: UUID) -> list[Utterance]:
        await self.get_dialog(dialog_id)
        rows = await self.session.scalars(
            select(Utterance)
            .where(
                Utterance.owner_id == self.owner_id,
                Utterance.dialog_id == dialog_id,
                Utterance.deleted_at.is_(None),
            )
            .order_by(Utterance.started_at, Utterance.sequence_no, Utterance.id)
        )
        return list(rows)

    async def create_utterance(
        self,
        dialog_id: UUID,
        data: UtteranceCreate,
        *,
        transcription_session_id: UUID | None = None,
        audio_chunk_id: UUID | None = None,
    ) -> Utterance:
        await lock_owner(self.session, self.owner_id)
        dialog = await self.get_dialog(dialog_id)
        if data.speaker_id is not None:
            await self.get_speaker(data.speaker_id)
        entity_id = data.id or new_uuid7()
        existing = await self.session.scalar(
            select(Utterance).where(
                Utterance.id == entity_id,
                Utterance.owner_id == self.owner_id,
            )
        )
        recognized_at = data.recognized_at or utc_now()
        duration_ms = max(0, round((data.ended_at - data.started_at).total_seconds() * 1000))
        if existing is not None:
            comparable = (
                existing.dialog_id,
                existing.source,
                existing.sequence_no,
                existing.started_at,
                existing.ended_at,
                existing.text,
                existing.speaker_id,
            )
            requested = (
                dialog_id,
                data.source,
                data.sequence_no,
                data.started_at,
                data.ended_at,
                data.text,
                data.speaker_id,
            )
            if comparable == requested:
                return existing
            raise self._append_only_conflict("utterance", existing, UtteranceRead)
        await self._ensure_id_available(Utterance, entity_id)
        utterance = Utterance(
            id=entity_id,
            owner_id=self.owner_id,
            dialog_id=dialog_id,
            source=data.source,
            sequence_no=data.sequence_no,
            device_name=data.device_name,
            speaker_id=data.speaker_id,
            started_at=data.started_at,
            ended_at=data.ended_at,
            recognized_at=recognized_at,
            language=data.language,
            language_probability=data.language_probability,
            text=data.text,
            duration_ms=duration_ms,
            transcription_session_id=transcription_session_id,
            audio_chunk_id=audio_chunk_id,
        )
        self.session.add(utterance)
        dialog.updated_at = utc_now()
        await self.session.flush()
        await self._record("utterance", utterance, "upsert", UtteranceRead)
        return utterance

    async def delete_utterance(self, utterance_id: UUID) -> Utterance:
        await lock_owner(self.session, self.owner_id)
        utterance = await self.session.scalar(
            select(Utterance).where(
                Utterance.id == utterance_id, Utterance.owner_id == self.owner_id
            )
        )
        if utterance is None:
            raise not_found("Utterance")
        if utterance.deleted_at is None:
            utterance.deleted_at = utc_now()
            self._bump(utterance)
            await self.session.flush()
            await add_domain_change(
                self.session,
                self.settings,
                owner_id=self.owner_id,
                entity_type="utterance",
                entity_id=utterance.id,
                operation="delete",
                server_version=utterance.server_version,
                payload={"id": str(utterance.id), "deleted_at": utterance.deleted_at.isoformat()},
                correlation_id=self.correlation_id,
            )
        return utterance

    async def search_utterances(self, dialog_id: UUID, query: str, limit: int) -> list[Utterance]:
        await self.get_dialog(dialog_id)
        escaped = query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        rows = await self.session.scalars(
            select(Utterance)
            .where(
                Utterance.owner_id == self.owner_id,
                Utterance.dialog_id == dialog_id,
                Utterance.deleted_at.is_(None),
                Utterance.text.ilike(f"%{escaped}%", escape="\\"),
            )
            .order_by(Utterance.started_at, Utterance.sequence_no, Utterance.id)
            .limit(limit)
        )
        return list(rows)

    async def get_speaker(self, speaker_id: UUID, *, include_deleted: bool = False) -> Speaker:
        query = select(Speaker).where(Speaker.id == speaker_id, Speaker.owner_id == self.owner_id)
        if not include_deleted:
            query = query.where(Speaker.deleted_at.is_(None))
        speaker = await self.session.scalar(query.execution_options(populate_existing=True))
        if speaker is None:
            raise not_found("Speaker")
        return speaker

    async def list_speakers(self) -> list[Speaker]:
        rows = await self.session.scalars(
            select(Speaker)
            .where(Speaker.owner_id == self.owner_id, Speaker.deleted_at.is_(None))
            .order_by(Speaker.created_at, Speaker.id)
        )
        return list(rows)

    async def create_speaker(self, data: SpeakerCreate) -> Speaker:
        await lock_owner(self.session, self.owner_id)
        entity_id = data.id or new_uuid7()
        existing = await self.session.scalar(
            select(Speaker).where(Speaker.id == entity_id, Speaker.owner_id == self.owner_id)
        )
        if existing is not None:
            if existing.display_name == data.display_name:
                return existing
            raise self._append_only_conflict("speaker", existing, SpeakerRead)
        await self._ensure_id_available(Speaker, entity_id)
        speaker = Speaker(id=entity_id, owner_id=self.owner_id, display_name=data.display_name)
        self.session.add(speaker)
        await self.session.flush()
        await self._record("speaker", speaker, "upsert", SpeakerRead)
        return speaker

    async def update_speaker(self, speaker_id: UUID, data: SpeakerPatch) -> Speaker:
        await lock_owner(self.session, self.owner_id)
        speaker = await self.get_speaker(speaker_id)
        canonical = await self._canonical_speaker(speaker)
        self._require_version(
            canonical.server_version, data.base_version, "speaker", SpeakerRead, canonical
        )
        canonical.display_name = data.display_name
        self._bump(canonical)
        await self.session.flush()
        await self._record("speaker", canonical, "upsert", SpeakerRead)
        return canonical

    async def delete_speaker_label(self, speaker_id: UUID) -> Speaker:
        await lock_owner(self.session, self.owner_id)
        speaker = await self.get_speaker(speaker_id, include_deleted=True)
        canonical = await self._canonical_speaker(speaker)
        family_ids = await self.session.scalars(
            select(Speaker.id).where(
                Speaker.owner_id == self.owner_id,
                (Speaker.id == canonical.id) | (Speaker.canonical_speaker_id == canonical.id),
            )
        )
        ids = list(family_ids)
        now = utc_now()
        voiceprints = list(
            await self.session.scalars(
                select(SpeakerVoiceprint).where(
                    SpeakerVoiceprint.owner_id == self.owner_id,
                    SpeakerVoiceprint.speaker_id.in_(ids),
                )
            )
        )
        for voiceprint in voiceprints:
            await add_domain_change(
                self.session,
                self.settings,
                owner_id=self.owner_id,
                entity_type="speaker_voiceprint",
                entity_id=voiceprint.id,
                operation="delete",
                server_version=voiceprint.server_version + 1,
                payload={"id": str(voiceprint.id), "deleted_at": now.isoformat()},
                correlation_id=self.correlation_id,
            )
        await self.session.execute(
            delete(SpeakerVoiceprint).where(
                SpeakerVoiceprint.owner_id == self.owner_id,
                SpeakerVoiceprint.speaker_id.in_(ids),
            )
        )
        for family_member in await self._speakers_by_ids(ids):
            if family_member.deleted_at is None:
                family_member.deleted_at = now
                self._bump(family_member, now)
                await add_domain_change(
                    self.session,
                    self.settings,
                    owner_id=self.owner_id,
                    entity_type="speaker",
                    entity_id=family_member.id,
                    operation="delete",
                    server_version=family_member.server_version,
                    payload={"id": str(family_member.id), "deleted_at": now.isoformat()},
                    correlation_id=self.correlation_id,
                )
        return canonical

    async def merge_speakers(self, source_ids: list[UUID], target_id: UUID) -> Speaker:
        await lock_owner(self.session, self.owner_id)
        target = await self._canonical_speaker(await self.get_speaker(target_id))
        sources: dict[UUID, Speaker] = {}
        for source_id in source_ids:
            canonical = await self._canonical_speaker(await self.get_speaker(source_id))
            if canonical.id != target.id:
                sources[canonical.id] = canonical
        now = utc_now()
        for source in sources.values():
            family = list(
                await self.session.scalars(
                    select(Speaker).where(
                        Speaker.owner_id == self.owner_id,
                        (Speaker.id == source.id) | (Speaker.canonical_speaker_id == source.id),
                    )
                )
            )
            for member in family:
                member.canonical_speaker_id = target.id
                self._bump(member, now)
                await self._record("speaker", member, "merge", SpeakerRead)
        self._bump(target, now)
        await self.session.flush()
        await self._record("speaker", target, "upsert", SpeakerRead)
        return target

    async def list_summaries(self, dialog_id: UUID) -> list[DialogSummary]:
        await self.get_dialog(dialog_id)
        rows = await self.session.scalars(
            select(DialogSummary)
            .where(
                DialogSummary.owner_id == self.owner_id,
                DialogSummary.dialog_id == dialog_id,
                DialogSummary.deleted_at.is_(None),
            )
            .order_by(DialogSummary.created_at.desc(), DialogSummary.id.desc())
        )
        return list(rows)

    async def create_summary(
        self,
        dialog_id: UUID,
        data: SummaryCreate,
        *,
        idempotency_key: str | None = None,
        request_sha256: str | None = None,
    ) -> DialogSummary:
        await lock_owner(self.session, self.owner_id)
        await self.get_dialog(dialog_id)
        entity_id = data.id or new_uuid7()
        existing = await self.session.scalar(
            select(DialogSummary).where(
                DialogSummary.id == entity_id,
                DialogSummary.owner_id == self.owner_id,
            )
        )
        if existing is not None:
            requested = (dialog_id, data.model, data.prompt_version, data.text)
            actual = (existing.dialog_id, existing.model, existing.prompt_version, existing.text)
            if requested == actual:
                return existing
            raise self._append_only_conflict("dialog_summary", existing, SummaryRead)
        await self._ensure_id_available(DialogSummary, entity_id)
        summary = DialogSummary(
            id=entity_id,
            owner_id=self.owner_id,
            dialog_id=dialog_id,
            model=data.model,
            model_label=data.model_label,
            prompt_version=data.prompt_version,
            text=data.text.strip(),
            source_utterance_count=data.source_utterance_count,
            completed_at=data.completed_at,
            idempotency_key=idempotency_key,
            request_sha256=request_sha256,
        )
        self.session.add(summary)
        await self.session.flush()
        await self._record("dialog_summary", summary, "upsert", SummaryRead)
        return summary

    async def _canonical_speaker(self, speaker: Speaker) -> Speaker:
        visited: set[UUID] = set()
        current = speaker
        while current.canonical_speaker_id is not None:
            if current.id in visited:
                raise AppError(
                    "INVALID_SPEAKER_CHAIN", "A speaker merge cycle was detected", status_code=409
                )
            visited.add(current.id)
            current = await self.get_speaker(current.canonical_speaker_id)
        return current

    async def _speakers_by_ids(self, ids: list[UUID]) -> list[Speaker]:
        rows = await self.session.scalars(
            select(Speaker).where(Speaker.owner_id == self.owner_id, Speaker.id.in_(ids))
        )
        return list(rows)

    async def _record(
        self,
        entity_type: str,
        entity: Any,
        operation: str,
        schema: type[Any],
    ) -> None:
        payload = schema.model_validate(entity).model_dump(mode="json")
        await add_domain_change(
            self.session,
            self.settings,
            owner_id=self.owner_id,
            entity_type=entity_type,
            entity_id=entity.id,
            operation=operation,
            server_version=entity.server_version,
            payload=payload,
            correlation_id=self.correlation_id,
        )

    async def _ensure_id_available(self, model: type[ModelT], entity_id: UUID) -> None:
        found = await self.session.scalar(select(model).where(model.id == entity_id))  # type: ignore[attr-defined]
        if found is not None:
            raise AppError(
                "ENTITY_ID_UNAVAILABLE",
                "The supplied cloud entity ID is unavailable",
                status_code=409,
            )

    @staticmethod
    def _bump(entity: Any, now: datetime | None = None) -> None:
        entity.server_version += 1
        entity.updated_at = now or utc_now()

    @staticmethod
    def _require_version(
        actual: int,
        base: int,
        entity_type: str,
        schema: type[Any],
        entity: Any,
    ) -> None:
        if actual != base:
            raise AppError(
                "SYNC_VERSION_CONFLICT",
                "The entity changed on another device",
                status_code=409,
                details={
                    "entity_type": entity_type,
                    "current": schema.model_validate(entity).model_dump(mode="json"),
                },
            )

    @staticmethod
    def _append_only_conflict(
        entity_type: str,
        entity: Any,
        schema: type[Any] = DialogRead,
    ) -> AppError:
        return AppError(
            "APPEND_ONLY_CONFLICT",
            "An append-only entity with this ID already has different content",
            status_code=409,
            details={
                "entity_type": entity_type,
                "current": jsonable_encoder(schema.model_validate(entity)),
            },
        )
