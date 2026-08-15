from __future__ import annotations

from datetime import UTC, datetime
from typing import Literal
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from pretty_listener_backend.db.models import AudioChunk, UsageLedger, UserProfile
from pretty_listener_backend.domain.schemas import UsageMetricRead, UsageRead
from pretty_listener_backend.errors import AppError
from pretty_listener_backend.settings import AppSettings

AUDIO_QUOTA_ERROR = "MONTHLY_AUDIO_QUOTA_EXCEEDED"
SUMMARY_QUOTA_ERROR = "MONTHLY_SUMMARY_TOKEN_QUOTA_EXCEEDED"


def month_bounds(now: datetime | None = None) -> tuple[datetime, datetime]:
    current = (now or datetime.now(UTC)).astimezone(UTC)
    start = current.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    if start.month == 12:
        end = start.replace(year=start.year + 1, month=1)
    else:
        end = start.replace(month=start.month + 1)
    return start, end


def estimate_tokens(text: str) -> int:
    """Conservative provider-independent estimate used before a billed request."""
    encoded_bytes = len(text.encode("utf-8"))
    return max(1, (encoded_bytes + 2) // 3)


class UsageService:
    def __init__(
        self,
        session: AsyncSession,
        settings: AppSettings,
        owner_id: UUID,
    ) -> None:
        self.session = session
        self.settings = settings
        self.owner_id = owner_id

    async def lock_owner(self) -> str:
        """Serialize quota decisions for one account until the transaction ends.

        PostgreSQL row locks make the subsequent aggregate-and-write sequence safe
        across API processes. SQLite ignores ``FOR UPDATE``; it remains suitable for
        functional tests, while concurrency coverage runs against PostgreSQL.
        """
        entitlement = await self.session.scalar(
            select(UserProfile.entitlement).where(UserProfile.id == self.owner_id).with_for_update()
        )
        return str(entitlement or "free")

    async def read(self, *, entitlement: str | None = None) -> UsageRead:
        resolved_entitlement = entitlement or await self._entitlement()
        period_start, period_end = month_bounds()
        audio_used = int(
            await self.session.scalar(
                select(func.coalesce(func.sum(AudioChunk.size_bytes), 0)).where(
                    AudioChunk.owner_id == self.owner_id,
                    AudioChunk.uploaded_at >= period_start,
                    AudioChunk.uploaded_at < period_end,
                )
            )
            or 0
        )
        summary_tokens_used = int(
            await self.session.scalar(
                select(
                    func.coalesce(
                        func.sum(UsageLedger.input_tokens + UsageLedger.output_tokens),
                        0,
                    )
                ).where(
                    UsageLedger.owner_id == self.owner_id,
                    UsageLedger.operation == "summary",
                    UsageLedger.created_at >= period_start,
                    UsageLedger.created_at < period_end,
                )
            )
            or 0
        )
        audio_limit = (
            self.settings.free_monthly_audio_bytes if resolved_entitlement == "free" else None
        )
        summary_limit = (
            self.settings.free_monthly_summary_tokens if resolved_entitlement == "free" else None
        )
        audio = self._metric(
            unit="bytes",
            used=audio_used,
            limit=audio_limit,
            exhausted_reason=AUDIO_QUOTA_ERROR,
        )
        summary = self._metric(
            unit="tokens",
            used=summary_tokens_used,
            limit=summary_limit,
            exhausted_reason=SUMMARY_QUOTA_ERROR,
        )
        return UsageRead(
            entitlement=resolved_entitlement,
            period_start=period_start,
            period_end=period_end,
            audio=audio,
            summary=summary,
            tokens_used=summary.used,
            tokens_limit=summary.limit,
            tokens_remaining=summary.remaining,
        )

    async def require_audio_capacity(
        self,
        incoming_bytes: int,
        *,
        entitlement: str | None = None,
        acquire_lock: bool = True,
    ) -> None:
        resolved_entitlement = (
            await self.lock_owner() if acquire_lock else str(entitlement or "free")
        )
        usage = await self.read(entitlement=resolved_entitlement)
        if usage.audio.limit is None:
            return
        if usage.audio.used + incoming_bytes <= usage.audio.limit:
            return
        raise self._quota_error(
            code=AUDIO_QUOTA_ERROR,
            message="The monthly audio quota has been reached",
            resource="audio",
            unit="bytes",
            used=usage.audio.used,
            limit=usage.audio.limit,
            requested=incoming_bytes,
            period_end=usage.period_end,
        )

    async def require_summary_capacity(
        self,
        requested_tokens: int,
        *,
        entitlement: str | None = None,
        acquire_lock: bool = True,
    ) -> None:
        resolved_entitlement = (
            await self.lock_owner() if acquire_lock else str(entitlement or "free")
        )
        usage = await self.read(entitlement=resolved_entitlement)
        if usage.summary.limit is None:
            return
        if usage.summary.used + requested_tokens <= usage.summary.limit:
            return
        raise self._quota_error(
            code=SUMMARY_QUOTA_ERROR,
            message="The monthly summary token quota has been reached",
            resource="summary",
            unit="tokens",
            used=usage.summary.used,
            limit=usage.summary.limit,
            requested=requested_tokens,
            period_end=usage.period_end,
        )

    async def _entitlement(self) -> str:
        value = await self.session.scalar(
            select(UserProfile.entitlement).where(UserProfile.id == self.owner_id)
        )
        return str(value or "free")

    @staticmethod
    def _metric(
        *,
        unit: Literal["bytes", "tokens"],
        used: int,
        limit: int | None,
        exhausted_reason: str,
    ) -> UsageMetricRead:
        if limit is None:
            return UsageMetricRead(
                unit=unit,
                used=used,
                limit=None,
                remaining=None,
                available=True,
            )
        remaining = max(0, limit - used)
        return UsageMetricRead(
            unit=unit,
            used=used,
            limit=limit,
            remaining=remaining,
            available=remaining > 0,
            reason=None if remaining > 0 else exhausted_reason,
        )

    @staticmethod
    def _quota_error(
        *,
        code: str,
        message: str,
        resource: str,
        unit: str,
        used: int,
        limit: int,
        requested: int,
        period_end: datetime,
    ) -> AppError:
        return AppError(
            code,
            message,
            status_code=429,
            details={
                "resource": resource,
                "unit": unit,
                "used": used,
                "limit": limit,
                "remaining": max(0, limit - used),
                "requested": requested,
                "period_end": period_end.isoformat(),
                "fallback": "local",
            },
        )
