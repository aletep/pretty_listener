from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from pretty_listener_backend.db.base import utc_now
from pretty_listener_backend.db.models import SyncOutbox
from pretty_listener_backend.logging import get_logger

from .bus import EventBus


async def publish_outbox_event(
    session: AsyncSession,
    event_bus: EventBus,
    outbox: SyncOutbox,
) -> bool:
    try:
        await event_bus.publish(outbox.topic, outbox.event_key, outbox.payload)
    except Exception as exc:
        outbox.publish_attempts += 1
        outbox.last_error = type(exc).__name__
        get_logger(outbox_id=str(outbox.id), topic=outbox.topic).warning(
            "outbox_publish_deferred",
            error_class=type(exc).__name__,
        )
        await session.flush()
        return False
    outbox.published_at = utc_now()
    outbox.publish_attempts += 1
    outbox.last_error = None
    await session.flush()
    return True
