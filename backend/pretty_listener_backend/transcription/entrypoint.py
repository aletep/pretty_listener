from __future__ import annotations

import asyncio
import json
import signal
from datetime import UTC, datetime
from typing import Any

from aiokafka import AIOKafkaConsumer, AIOKafkaProducer
from pydantic import ValidationError

from pretty_listener_backend.db import Database
from pretty_listener_backend.events.contracts import ChunkQueuedPayload, EventEnvelope
from pretty_listener_backend.events.kafka import kafka_client_kwargs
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
        max_poll_interval_ms=resolved.kafka_max_poll_interval_seconds * 1000,
        **kafka_client_kwargs(resolved),
    )
    producer = AIOKafkaProducer(
        bootstrap_servers=resolved.kafka_bootstrap_servers,
        client_id=f"{resolved.kafka_client_id}-worker-dlq",
        value_serializer=lambda value: json.dumps(value, separators=(",", ":")).encode(),
        **kafka_client_kwargs(resolved),
    )
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for signum in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(signum, stop.set)
    await consumer.start()
    await producer.start()
    get_logger().info("transcription_worker_started")
    try:
        while not stop.is_set():
            batch = await consumer.getmany(timeout_ms=1000, max_records=1)
            for partition, messages in batch.items():
                for message in messages:
                    try:
                        raw_event: dict[str, Any] = json.loads(message.value.decode("utf-8"))
                        # Validate the wire envelope before handing it to the worker.
                        # Only malformed Kafka input belongs in the DLQ; a
                        # ValidationError raised later while persisting a provider
                        # result must remain retryable instead of committing and
                        # stranding the claimed chunk forever.
                        EventEnvelope[ChunkQueuedPayload].model_validate(raw_event)
                    except (json.JSONDecodeError, UnicodeDecodeError, ValidationError) as exc:
                        await producer.send_and_wait(
                            resolved.kafka_deadletter_topic,
                            {
                                "failed_at": datetime.now(UTC).isoformat(),
                                "source_topic": message.topic,
                                "source_partition": message.partition,
                                "source_offset": message.offset,
                                "error_class": type(exc).__name__,
                                "error_message": str(exc)[:1000],
                                "raw_value": message.value.decode("utf-8", errors="replace")[
                                    :65536
                                ],
                            },
                            key=message.key,
                        )
                        await consumer.commit()
                        continue
                    try:
                        await worker.process(raw_event)
                    except Exception as exc:
                        get_logger().exception(
                            "transcription_event_retry_scheduled",
                            error_class=type(exc).__name__,
                            topic=message.topic,
                            partition=message.partition,
                            offset=message.offset,
                        )
                        consumer.seek(partition, message.offset)
                        await asyncio.sleep(1)
                    else:
                        await consumer.commit()
    finally:
        await producer.stop()
        await consumer.stop()
        await database.dispose()
        get_logger().info("transcription_worker_stopped")


def run() -> None:
    asyncio.run(worker_main())


if __name__ == "__main__":
    run()
