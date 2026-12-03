from __future__ import annotations

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from .models import UserProfile


async def lock_owner(session: AsyncSession, owner_id: UUID) -> str:
    """Serialize one account's mutations until the transaction commits.

    Take this lock before reading mutable entities or acquiring session/chunk
    locks. Besides preventing lost updates, this keeps SyncChange/RealtimeEvent
    sequence allocation in commit order for each owner: a pull cursor must never
    advance past another transaction's uncommitted event.

    PostgreSQL supplies the row lock. SQLite ignores FOR UPDATE and is used only
    for functional tests; concurrency regressions run against PostgreSQL.
    """
    entitlement = await session.scalar(
        select(UserProfile.entitlement).where(UserProfile.id == owner_id).with_for_update()
    )
    return str(entitlement or "free")
