from __future__ import annotations

import asyncio
import signal

from sqlalchemy import select

from pretty_listener_backend.db import Database
from pretty_listener_backend.db.models import SyncOutbox
from pretty_listener_backend.events.bus import build_event_bus
from pretty_listener_backend.events.publisher import publish_outbox_event
from pretty_listener_backend.logging import configure_logging, get_logger
from pretty_listener_backend.settings import AppSettings


async def outbox_main(settings: AppSettings | None = None) -> None:
    resolved = settings or AppSettings()
    configure_logging(resolved.log_level)
    database = Database(resolved)
    event_bus = build_event_bus(resolved)
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for signum in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(signum, stop.set)
    await event_bus.start()
    get_logger().info("outbox_publisher_started")
    try:
        while not stop.is_set():
            published = 0
            async with database.session_factory() as session:
                rows = list(
                    await session.scalars(
                        select(SyncOutbox)
                        .where(SyncOutbox.published_at.is_(None))
                        .order_by(SyncOutbox.created_at)
                        .limit(100)
                        .with_for_update(skip_locked=True)
                    )
                )
                for outbox in rows:
                    if await publish_outbox_event(session, event_bus, outbox):
                        published += 1
                await session.commit()
            if published == 0:
                try:
                    await asyncio.wait_for(stop.wait(), timeout=0.5)
                except TimeoutError:
                    pass
    finally:
        await event_bus.stop()
        await database.dispose()
        get_logger().info("outbox_publisher_stopped")


def run() -> None:
    asyncio.run(outbox_main())


if __name__ == "__main__":
    run()
