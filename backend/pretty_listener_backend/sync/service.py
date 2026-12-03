from __future__ import annotations

from typing import Any, Literal
from uuid import UUID

from fastapi.encoders import jsonable_encoder
from pydantic import ValidationError
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from pretty_listener_backend.db.base import utc_now
from pretty_listener_backend.db.locking import lock_owner
from pretty_listener_backend.db.models import (
    Device,
    SpeakerVoiceprint,
    SyncChange,
    SyncOperation,
    UtteranceVoiceprint,
)
from pretty_listener_backend.domain.schemas import (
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
    VoiceprintCreate,
)
from pretty_listener_backend.domain.service import DomainService
from pretty_listener_backend.domain.voiceprints import VoiceprintService
from pretty_listener_backend.errors import AppError, not_found
from pretty_listener_backend.settings import AppSettings

from .cursor import CursorCodec
from .schemas import (
    BootstrapManifestResponse,
    ManifestItem,
    SyncChangeRead,
    SyncMutation,
    SyncOperationResult,
)


class SyncService:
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
        self.cursor_codec = CursorCodec(settings.cursor_signing_key.get_secret_value())
        self.domain = DomainService(session, settings, owner_id, correlation_id)
        self.voiceprints = VoiceprintService(session, settings, owner_id, correlation_id)

    async def require_device(self, device_id: UUID) -> Device:
        device = await self.session.scalar(
            select(Device).where(
                Device.id == device_id,
                Device.owner_id == self.owner_id,
                Device.revoked_at.is_(None),
                Device.deleted_at.is_(None),
            )
        )
        if device is None:
            raise not_found("Device")
        device.last_seen_at = utc_now()
        return device

    async def push(
        self, device_id: UUID, operations: list[SyncMutation]
    ) -> list[SyncOperationResult]:
        await lock_owner(self.session, self.owner_id)
        await self.require_device(device_id)
        results: list[SyncOperationResult] = []
        for mutation in operations:
            duplicate = await self.session.scalar(
                select(SyncOperation).where(
                    SyncOperation.owner_id == self.owner_id,
                    SyncOperation.operation_id == mutation.operation_id,
                )
            )
            if duplicate is not None:
                previous = SyncOperationResult.model_validate(duplicate.result)
                results.append(previous.model_copy(update={"status": "duplicate"}))
                continue

            result: SyncOperationResult
            try:
                async with self.session.begin_nested():
                    entity, version = await self._apply(mutation)
                    result = SyncOperationResult(
                        operation_id=mutation.operation_id,
                        status="applied",
                        entity_type=mutation.entity_type,
                        entity_id=mutation.entity_id,
                        server_version=version,
                        entity=entity,
                    )
            except AppError as exc:
                status: Literal["conflict", "rejected"] = (
                    "conflict" if exc.status_code == 409 else "rejected"
                )
                result = SyncOperationResult(
                    operation_id=mutation.operation_id,
                    status=status,
                    entity_type=mutation.entity_type,
                    entity_id=mutation.entity_id,
                    error={
                        "code": exc.code,
                        "message": exc.message,
                        "details": jsonable_encoder(exc.details),
                    },
                )
            except (ValidationError, KeyError, TypeError, ValueError) as exc:
                details = (
                    {"errors": exc.errors(include_url=False)}
                    if isinstance(exc, ValidationError)
                    else {"reason": str(exc)[:500]}
                )
                result = SyncOperationResult(
                    operation_id=mutation.operation_id,
                    status="rejected",
                    entity_type=mutation.entity_type,
                    entity_id=mutation.entity_id,
                    error={
                        "code": "INVALID_SYNC_PAYLOAD",
                        "message": "The mutation payload is invalid",
                        "details": details,
                    },
                )

            stored = SyncOperation(
                owner_id=self.owner_id,
                operation_id=mutation.operation_id,
                device_id=device_id,
                entity_type=mutation.entity_type,
                entity_id=mutation.entity_id,
                operation=mutation.operation,
                result=result.model_dump(mode="json"),
            )
            self.session.add(stored)
            await self.session.flush()
            results.append(result)
        return results

    async def changes(
        self, cursor: str | None, limit: int
    ) -> tuple[list[SyncChangeRead], str, bool]:
        position = int(self.cursor_codec.decode(cursor)["c"])
        rows = list(
            await self.session.scalars(
                select(SyncChange)
                .where(SyncChange.owner_id == self.owner_id, SyncChange.cursor > position)
                .order_by(SyncChange.cursor)
                .limit(limit + 1)
            )
        )
        has_more = len(rows) > limit
        selected = rows[:limit]
        changes = [await self.materialize_change(row) for row in selected]
        next_position = selected[-1].cursor if selected else position
        return changes, self.cursor_codec.encode(next_position), has_more

    async def latest_cursor_value(self) -> int:
        value = await self.session.scalar(
            select(func.max(SyncChange.cursor)).where(SyncChange.owner_id == self.owner_id)
        )
        return int(value or 0)

    async def manifest(
        self, device_id: UUID, client_items: list[ManifestItem]
    ) -> BootstrapManifestResponse:
        await self.require_device(device_id)
        latest = await self._latest_change_map()
        client: dict[tuple[str, UUID], ManifestItem] = {
            (item.entity_type, item.entity_id): item for item in client_items
        }
        upload: list[ManifestItem] = []
        download: list[ManifestItem] = []

        for key, client_item in client.items():
            server_change = latest.get(key)
            if server_change is None:
                upload.append(client_item)
            elif server_change.entity_version > client_item.server_version:
                download.append(self._manifest_from_change(server_change))
            elif server_change.entity_version < client_item.server_version:
                upload.append(client_item)
        for key, server_change in latest.items():
            if key not in client:
                download.append(self._manifest_from_change(server_change))
        # Advance only through the rows used to build this manifest. A second
        # query could see a new commit whose entities are absent from the result.
        cursor_value = max((change.cursor for change in latest.values()), default=0)
        return BootstrapManifestResponse(
            cursor=self.cursor_codec.encode(cursor_value),
            upload_required=sorted(
                upload, key=lambda item: (item.entity_type, str(item.entity_id))
            ),
            download_required=sorted(
                download, key=lambda item: (item.entity_type, str(item.entity_id))
            ),
        )

    async def bootstrap_page(
        self, page_token: str | None, limit: int
    ) -> tuple[list[SyncChangeRead], str | None, str]:
        if page_token:
            token = self.cursor_codec.decode(page_token, purpose="bootstrap")
            snapshot_cursor = int(token["s"])
            offset = int(token.get("o", 0))
        else:
            snapshot_cursor = await self.latest_cursor_value()
            offset = 0
        rows = list(
            await self.session.scalars(
                select(SyncChange)
                .where(
                    SyncChange.owner_id == self.owner_id,
                    SyncChange.cursor <= snapshot_cursor,
                )
                .order_by(SyncChange.cursor)
            )
        )
        latest: dict[tuple[str, UUID], SyncChange] = {}
        for row in rows:
            latest[(row.entity_type, row.entity_id)] = row
        stable = sorted(latest.values(), key=lambda row: (row.entity_type, str(row.entity_id)))
        selected = stable[offset : offset + limit]
        items = [await self.materialize_change(row) for row in selected]
        next_offset = offset + len(selected)
        next_token = None
        if next_offset < len(stable):
            next_token = self.cursor_codec.encode(
                0,
                purpose="bootstrap",
                extra={"s": snapshot_cursor, "o": next_offset},
            )
        return items, next_token, self.cursor_codec.encode(snapshot_cursor)

    async def materialize_change(self, change: SyncChange) -> SyncChangeRead:
        payload = dict(change.payload)
        if change.operation != "delete" and change.entity_type == "speaker_voiceprint":
            voiceprint = await self.session.scalar(
                select(SpeakerVoiceprint).where(
                    SpeakerVoiceprint.id == change.entity_id,
                    SpeakerVoiceprint.owner_id == self.owner_id,
                )
            )
            if voiceprint is not None:
                payload = self.voiceprints.speaker_read(voiceprint).model_dump(mode="json")
        elif change.operation != "delete" and change.entity_type == "utterance_voiceprint":
            voiceprint = await self.session.scalar(
                select(UtteranceVoiceprint).where(
                    UtteranceVoiceprint.id == change.entity_id,
                    UtteranceVoiceprint.owner_id == self.owner_id,
                )
            )
            if voiceprint is not None:
                payload = self.voiceprints.utterance_read(voiceprint).model_dump(mode="json")
        return SyncChangeRead(
            cursor=self.cursor_codec.encode(change.cursor),
            entity_type=change.entity_type,
            entity_id=change.entity_id,
            operation=change.operation,
            server_version=change.entity_version,
            payload=payload,
        )

    async def _apply(self, mutation: SyncMutation) -> tuple[dict[str, Any], int]:
        operation = mutation.operation
        payload = dict(mutation.payload)
        payload["id"] = mutation.entity_id

        if mutation.entity_type == "dialog":
            if operation in {"create", "upsert"} and mutation.base_version is None:
                dialog_entity = await self.domain.create_dialog(
                    DialogCreate.model_validate(payload)
                )
            elif operation in {"update", "upsert"}:
                patch = DialogPatch(
                    title=payload.get("title", ""),
                    base_version=self._required_base(mutation),
                )
                dialog_entity = await self.domain.update_dialog(mutation.entity_id, patch)
            elif operation == "delete":
                dialog_entity = await self.domain.delete_dialog(
                    mutation.entity_id, mutation.base_version
                )
            else:
                raise self._unsupported(mutation)
            return DialogRead.model_validate(dialog_entity).model_dump(
                mode="json"
            ), dialog_entity.server_version

        if mutation.entity_type == "utterance":
            if operation in {"create", "upsert"}:
                dialog_id = UUID(str(payload.pop("dialog_id")))
                utterance_entity = await self.domain.create_utterance(
                    dialog_id, UtteranceCreate.model_validate(payload)
                )
            elif operation == "delete":
                utterance_entity = await self.domain.delete_utterance(mutation.entity_id)
            else:
                raise AppError(
                    "APPEND_ONLY_ENTITY",
                    "Utterances cannot be updated",
                    status_code=409,
                )
            return UtteranceRead.model_validate(utterance_entity).model_dump(
                mode="json"
            ), utterance_entity.server_version

        if mutation.entity_type == "speaker":
            if operation in {"create", "upsert"} and mutation.base_version is None:
                speaker_entity = await self.domain.create_speaker(
                    SpeakerCreate.model_validate(payload)
                )
            elif operation in {"update", "upsert"}:
                speaker_entity = await self.domain.update_speaker(
                    mutation.entity_id,
                    SpeakerPatch(
                        display_name=payload.get("display_name", ""),
                        base_version=self._required_base(mutation),
                    ),
                )
            elif operation == "delete":
                speaker_entity = await self.domain.delete_speaker_label(mutation.entity_id)
            elif operation == "merge":
                source_ids = [UUID(str(value)) for value in payload.get("source_ids", [])]
                target_id = UUID(str(payload.get("target_id", mutation.entity_id)))
                speaker_entity = await self.domain.merge_speakers(source_ids, target_id)
            else:
                raise self._unsupported(mutation)
            return SpeakerRead.model_validate(speaker_entity).model_dump(
                mode="json"
            ), speaker_entity.server_version

        if mutation.entity_type == "dialog_summary":
            if operation not in {"create", "upsert"}:
                raise AppError(
                    "APPEND_ONLY_ENTITY",
                    "Summaries cannot be updated",
                    status_code=409,
                )
            dialog_id = UUID(str(payload.pop("dialog_id")))
            summary_entity = await self.domain.create_summary(
                dialog_id, SummaryCreate.model_validate(payload)
            )
            return SummaryRead.model_validate(summary_entity).model_dump(
                mode="json"
            ), summary_entity.server_version

        if mutation.entity_type == "speaker_voiceprint":
            if operation not in {"create", "upsert"}:
                raise self._unsupported(mutation)
            speaker_id = UUID(str(payload.pop("speaker_id")))
            speaker_voiceprint = await self.voiceprints.upload_speaker_voiceprint(
                speaker_id, VoiceprintCreate.model_validate(payload)
            )
            read = self.voiceprints.speaker_read(speaker_voiceprint)
            return read.model_dump(mode="json"), speaker_voiceprint.server_version

        if mutation.entity_type == "utterance_voiceprint":
            if operation not in {"create", "upsert"}:
                raise self._unsupported(mutation)
            utterance_id = UUID(str(payload.pop("utterance_id")))
            utterance_voiceprint = await self.voiceprints.upload_utterance_voiceprint(
                utterance_id, VoiceprintCreate.model_validate(payload)
            )
            read = self.voiceprints.utterance_read(utterance_voiceprint)
            return read.model_dump(mode="json"), utterance_voiceprint.server_version

        raise self._unsupported(mutation)

    async def _latest_change_map(self) -> dict[tuple[str, UUID], SyncChange]:
        rows = await self.session.scalars(
            select(SyncChange)
            .where(SyncChange.owner_id == self.owner_id)
            .order_by(SyncChange.cursor)
        )
        latest: dict[tuple[str, UUID], SyncChange] = {}
        for row in rows:
            latest[(row.entity_type, row.entity_id)] = row
        return latest

    @staticmethod
    def _manifest_from_change(change: SyncChange) -> ManifestItem:
        return ManifestItem(
            entity_type=change.entity_type,
            entity_id=change.entity_id,
            server_version=change.entity_version,
            deleted=change.operation == "delete",
        )

    @staticmethod
    def _required_base(mutation: SyncMutation) -> int:
        if mutation.base_version is None:
            raise AppError(
                "BASE_VERSION_REQUIRED",
                "base_version is required for this mutation",
                status_code=400,
            )
        return mutation.base_version

    @staticmethod
    def _unsupported(mutation: SyncMutation) -> AppError:
        return AppError(
            "UNSUPPORTED_SYNC_OPERATION",
            "This entity/operation combination is not supported",
            status_code=400,
            details={
                "entity_type": mutation.entity_type,
                "operation": mutation.operation,
            },
        )
