from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass
from typing import Any, Protocol

from aiokafka import AIOKafkaProducer

from pretty_listener_backend.settings import AppSettings

from .kafka import kafka_client_kwargs


@dataclass(frozen=True)
class PublishedMessage:
    topic: str
    key: str
    value: dict[str, Any]


class EventBus(Protocol):
    async def start(self) -> None: ...

    async def stop(self) -> None: ...

    async def publish(self, topic: str, key: str, value: dict[str, Any]) -> None: ...


class InMemoryEventBus:
    def __init__(self) -> None:
        self.messages: list[PublishedMessage] = []
        self.queue: asyncio.Queue[PublishedMessage] = asyncio.Queue()

    async def start(self) -> None:
        return None

    async def stop(self) -> None:
        return None

    async def publish(self, topic: str, key: str, value: dict[str, Any]) -> None:
        message = PublishedMessage(topic=topic, key=key, value=value)
        self.messages.append(message)
        await self.queue.put(message)


class KafkaEventBus:
    def __init__(self, settings: AppSettings) -> None:
        self._producer = AIOKafkaProducer(
            bootstrap_servers=settings.kafka_bootstrap_servers,
            client_id=settings.kafka_client_id,
            acks="all",
            enable_idempotence=True,
            value_serializer=lambda value: json.dumps(
                value, separators=(",", ":"), ensure_ascii=False
            ).encode("utf-8"),
            key_serializer=lambda value: value.encode("utf-8"),
            **kafka_client_kwargs(settings),
        )
        self._started = False

    async def start(self) -> None:
        await self._producer.start()
        self._started = True

    async def stop(self) -> None:
        if self._started:
            await self._producer.stop()
            self._started = False

    async def publish(self, topic: str, key: str, value: dict[str, Any]) -> None:
        await self._producer.send_and_wait(topic, value=value, key=key)


def build_event_bus(settings: AppSettings) -> EventBus:
    if settings.event_bus_backend == "memory":
        return InMemoryEventBus()
    return KafkaEventBus(settings)
