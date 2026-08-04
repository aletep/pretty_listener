from __future__ import annotations

import asyncio
import json
import signal

from aiokafka import AIOKafkaConsumer

from pretty_listener_backend.db import Database
from pretty_listener_backend.logging import configure_logging, get_logger
from pretty_listener_backend.providers import ProviderRouter
from pretty_listener_backend.settings import AppSettings
from pretty_listener_backend.storage import build_object_storage

from .worker import TranscriptionWorker


async def worker_main(settings: AppSettings | None = None) -> None:
    resolved = settings or AppSettings()
    configure_logging(resolved.log_level)
    database = Database(resolved)
    storage = build_object_storage(resolved)
    worker = TranscriptionWorker(
        database.session_factory,
        resolved,
        storage,
        ProviderRouter(resolved),
    )
    consumer = AIOKafkaConsumer(
        resolved.kafka_chunks_topic,
        bootstrap_servers=resolved.kafka_bootstrap_servers,
        group_id=resolved.kafka_consumer_group,
        client_id=f"{resolved.kafka_client_id}-worker",
        enable_auto_commit=False,
        auto_offset_reset="earliest",
        value_deserializer=lambda value: json.loads(value.decode("utf-8")),
    )
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for signum in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(signum, stop.set)
    await consumer.start()
    get_logger().info("transcription_worker_started")
    try:
        while not stop.is_set():
            batch = await consumer.getmany(timeout_ms=1000, max_records=20)
            for messages in batch.values():
                for message in messages:
                    await worker.process(message.value)
            if batch:
                await consumer.commit()
    finally:
        await consumer.stop()
        await database.dispose()
        get_logger().info("transcription_worker_stopped")


def run() -> None:
    asyncio.run(worker_main())


if __name__ == "__main__":
    run()
