from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from typing import Any, cast
from uuid import UUID

from sqlalchemy import or_, select
from sqlalchemy.dialects.postgresql import insert as postgresql_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.engine import CursorResult
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from pretty_listener_backend.db.base import utc_now
from pretty_listener_backend.db.models import AudioChunk, ObjectCleanupTask
from pretty_listener_backend.ids import new_uuid7
from pretty_listener_backend.logging import get_logger
from pretty_listener_backend.settings import AppSettings
from pretty_listener_backend.storage import ObjectStorage


async def enqueue_audio_cleanup(
    session: AsyncSession,
    chunk: AudioChunk,
    reason: str,
) -> bool:
    """Persist an idempotent delete request in the caller's transaction."""
    now = utc_now()
    values: dict[str, Any] = {
        "id": new_uuid7(),
        "owner_id": chunk.owner_id,
        "chunk_id": chunk.id,
        "generation": chunk.generation,
        "object_key": chunk.object_key,
        "reason": reason[:64],
        "state": "pending",
        "attempts": 0,
        "next_attempt_at": now,
        "created_at": now,
        "updated_at": now,
    }
    dialect = session.get_bind().dialect.name
    if dialect == "postgresql":
        pg_statement = postgresql_insert(ObjectCleanupTask).values(**values)
        pg_statement = pg_statement.on_conflict_do_nothing(
            index_elements=["chunk_id", "generation"]
        )
        result = await session.execute(pg_statement)
    elif dialect == "sqlite":
        sqlite_statement = sqlite_insert(ObjectCleanupTask).values(**values)
        sqlite_statement = sqlite_statement.on_conflict_do_nothing(
            index_elements=["chunk_id", "generation"]
        )
        result = await session.execute(sqlite_statement)
    else:
        existing = await session.scalar(
            select(ObjectCleanupTask.id).where(
                ObjectCleanupTask.chunk_id == chunk.id,
                ObjectCleanupTask.generation == chunk.generation,
            )
        )
        if existing is not None:
            return False
        session.add(ObjectCleanupTask(**values))
        await session.flush()
        return True
    return bool(cast(CursorResult[Any], result).rowcount)


@dataclass(frozen=True)
class CleanupOutcome:
    task_id: UUID
    object_key: str
    state: str


class CleanupWorker:
    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        settings: AppSettings,
        storage: ObjectStorage,
    ) -> None:
        self.session_factory = session_factory
        self.settings = settings
        self.storage = storage

    async def process_one(self) -> CleanupOutcome | None:
        claimed = await self._claim()
        if claimed is None:
            return None
        task_id, token, object_key = claimed
        try:
            await self.storage.delete(object_key)
        except Exception as exc:
            await self._retry(task_id, token, exc)
            return CleanupOutcome(task_id, object_key, "pending")
        await self._complete(task_id, token)
        return CleanupOutcome(task_id, object_key, "completed")

    async def _claim(self) -> tuple[UUID, UUID, str] | None:
        now = utc_now()
        token = new_uuid7()
        async with self.session_factory() as session:
            task = await session.scalar(
                select(ObjectCleanupTask)
                .where(
                    ObjectCleanupTask.next_attempt_at <= now,
                    or_(
                        ObjectCleanupTask.state == "pending",
                        (
                            (ObjectCleanupTask.state == "processing")
                            & (ObjectCleanupTask.lease_until < now)
                        ),
                    ),
                )
                .order_by(ObjectCleanupTask.next_attempt_at, ObjectCleanupTask.created_at)
                .with_for_update(skip_locked=True)
                .limit(1)
            )
            if task is None:
                return None
            task.state = "processing"
            task.attempts += 1
            task.lease_token = token
            task.lease_until = now + timedelta(seconds=self.settings.cleanup_lease_seconds)
            task.updated_at = now
            await session.commit()
            return task.id, token, task.object_key

    async def _complete(self, task_id: UUID, token: UUID) -> None:
        async with self.session_factory() as session:
            task = await session.scalar(
                select(ObjectCleanupTask).where(
                    ObjectCleanupTask.id == task_id,
                    ObjectCleanupTask.lease_token == token,
                    ObjectCleanupTask.state == "processing",
                )
            )
            if task is None:
                return
            now = utc_now()
            task.state = "completed"
            task.completed_at = now
            task.lease_token = None
            task.lease_until = None
            task.last_error = None
            task.updated_at = now
            await session.commit()

    async def _retry(self, task_id: UUID, token: UUID, exc: Exception) -> None:
        async with self.session_factory() as session:
            task = await session.scalar(
                select(ObjectCleanupTask).where(
                    ObjectCleanupTask.id == task_id,
                    ObjectCleanupTask.lease_token == token,
                    ObjectCleanupTask.state == "processing",
                )
            )
            if task is None:
                return
            now = utc_now()
            delay = min(2 ** min(task.attempts, 16), self.settings.cleanup_max_backoff_seconds)
            task.state = "pending"
            task.next_attempt_at = now + timedelta(seconds=delay)
            task.lease_token = None
            task.lease_until = None
            task.last_error = str(exc)[:1000]
            task.updated_at = now
            await session.commit()
        get_logger(task_id=str(task_id), object_key=task.object_key).warning(
            "object_cleanup_retry_scheduled",
            error_class=type(exc).__name__,
            delay_seconds=delay,
        )
