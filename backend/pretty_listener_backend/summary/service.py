from __future__ import annotations

import hashlib
import json
from typing import cast
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from pretty_listener_backend.db.base import utc_now
from pretty_listener_backend.db.models import DialogSummary, UsageLedger
from pretty_listener_backend.domain.schemas import SummaryCreate, SummaryJobCreate
from pretty_listener_backend.domain.service import DomainService
from pretty_listener_backend.errors import AppError
from pretty_listener_backend.settings import AppSettings
from pretty_listener_backend.usage import UsageService, estimate_tokens

from .provider import SummaryProvider


class SummaryJobService:
    def __init__(
        self,
        session: AsyncSession,
        settings: AppSettings,
        provider: SummaryProvider,
        owner_id: UUID,
        correlation_id: str,
    ) -> None:
        self.session = session
        self.settings = settings
        self.provider = provider
        self.owner_id = owner_id
        self.correlation_id = correlation_id

    async def generate(
        self,
        dialog_id: UUID,
        data: SummaryJobCreate,
        *,
        idempotency_key: str | None,
    ) -> tuple[DialogSummary, bool]:
        transcript = data.transcript
        if len(transcript) > self.settings.summary_max_transcript_chars:
            raise AppError(
                "SUMMARY_TRANSCRIPT_TOO_LARGE",
                "The transcript exceeds the configured summary limit",
                status_code=413,
                details={"max_characters": self.settings.summary_max_transcript_chars},
            )
        normalized_key = self._normalize_idempotency_key(idempotency_key)
        request_sha256 = self._request_sha256(dialog_id, data)
        if normalized_key:
            existing = await self._find_idempotent_summary(normalized_key)
            if existing is not None:
                self._validate_idempotent_replay(existing, request_sha256)
                return existing, True

        domain = DomainService(
            self.session,
            self.settings,
            self.owner_id,
            self.correlation_id,
        )
        await domain.get_dialog(dialog_id)
        usage = UsageService(self.session, self.settings, self.owner_id)
        entitlement = await usage.lock_owner()
        # The first lookup is the fast replay path. This second lookup is what
        # prevents two API processes from invoking the provider for the same key:
        # both contend on the account row, then the waiter observes the commit.
        if normalized_key:
            existing = await self._find_idempotent_summary(normalized_key)
            if existing is not None:
                self._validate_idempotent_replay(existing, request_sha256)
                return existing, True
        requested_tokens = (
            estimate_tokens(transcript) + self.settings.summary_max_output_tokens + 256
        )
        await usage.require_summary_capacity(
            requested_tokens,
            entitlement=entitlement,
            acquire_lock=False,
        )
        result = await self.provider.summarize(transcript, language=data.language)
        source_count = data.source_utterance_count
        if source_count is None:
            source_count = max(1, sum(1 for line in transcript.splitlines() if line.strip()))
        try:
            summary = await domain.create_summary(
                dialog_id,
                SummaryCreate(
                    model=result.model,
                    model_label=data.model_label or self.settings.summary_model_label,
                    prompt_version=data.prompt_version or self.settings.summary_prompt_version,
                    text=result.text,
                    source_utterance_count=source_count,
                    completed_at=utc_now(),
                ),
                idempotency_key=normalized_key,
                request_sha256=request_sha256,
            )
        except IntegrityError:
            await self.session.rollback()
            if normalized_key:
                concurrent = await self._find_idempotent_summary(normalized_key)
                if concurrent is not None:
                    self._validate_idempotent_replay(concurrent, request_sha256)
                    return concurrent, True
            raise
        self.session.add(
            UsageLedger(
                owner_id=self.owner_id,
                dialog_summary_id=summary.id,
                operation="summary",
                provider_name=result.provider_name,
                model=result.model,
                seconds=0,
                requests=1,
                input_bytes=len(transcript.encode("utf-8")),
                input_tokens=result.input_tokens,
                output_tokens=result.output_tokens,
            )
        )
        await self.session.flush()
        return summary, False

    async def _find_idempotent_summary(self, key: str) -> DialogSummary | None:
        return cast(
            DialogSummary | None,
            await self.session.scalar(
                select(DialogSummary).where(
                    DialogSummary.owner_id == self.owner_id,
                    DialogSummary.idempotency_key == key,
                )
            ),
        )

    @staticmethod
    def _validate_idempotent_replay(
        existing: DialogSummary,
        request_sha256: str,
    ) -> None:
        if existing.request_sha256 == request_sha256:
            return
        raise AppError(
            "IDEMPOTENCY_KEY_REUSED",
            "The idempotency key was already used for another summary request",
            status_code=409,
        )

    @staticmethod
    def _request_sha256(dialog_id: UUID, data: SummaryJobCreate) -> str:
        canonical = json.dumps(
            {
                "dialog_id": str(dialog_id),
                "body": data.model_dump(mode="json"),
            },
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        return hashlib.sha256(canonical).hexdigest()

    @staticmethod
    def _normalize_idempotency_key(value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.strip()
        if not normalized:
            return None
        if len(normalized) > 255:
            raise AppError(
                "INVALID_IDEMPOTENCY_KEY",
                "The idempotency key is too long",
                status_code=400,
                details={"max_characters": 255},
            )
        return normalized
