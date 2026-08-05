from __future__ import annotations

import asyncio
import signal

from pretty_listener_backend.db import Database
from pretty_listener_backend.logging import configure_logging, get_logger
from pretty_listener_backend.settings import AppSettings
from pretty_listener_backend.storage import build_object_storage

from .service import CleanupWorker


async def cleanup_main(settings: AppSettings | None = None) -> None:
    resolved = settings or AppSettings()
    configure_logging(resolved.log_level)
    database = Database(resolved)
    worker = CleanupWorker(
        database.session_factory,
        resolved,
        build_object_storage(resolved),
    )
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for signum in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(signum, stop.set)
    get_logger().info("object_cleanup_worker_started")
    try:
        while not stop.is_set():
            outcome = await worker.process_one()
            if outcome is None:
                try:
                    await asyncio.wait_for(stop.wait(), timeout=resolved.cleanup_poll_seconds)
                except TimeoutError:
                    pass
    finally:
        await database.dispose()
        get_logger().info("object_cleanup_worker_stopped")


def run() -> None:
    asyncio.run(cleanup_main())


if __name__ == "__main__":
    run()
