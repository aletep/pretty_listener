from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from pretty_listener_backend.db.locking import lock_owner
from pretty_listener_backend.db.models import RealtimeEvent, SyncChange, SyncOutbox
from pretty_listener_backend.ids import new_uuid7
from pretty_listener_backend.settings import AppSettings
from pretty_listener_backend.sync.cursor import CursorCodec

from .contracts import DomainChangePayload, EventEnvelope


async def add_outbox_event(
    session: AsyncSession,
    *,
    owner_id: UUID,
    topic: str,
    event_key: str,
    event_type: str,
    payload: dict[str, Any],
    correlation_id: str,
    causation_id: UUID | None = None,
) -> SyncOutbox:
    outbox_id = new_uuid7()
    envelope = EventEnvelope[dict[str, Any]](
        event_id=outbox_id,
        event_type=event_type,
        correlation_id=correlation_id,
        causation_id=causation_id,
        owner_id=owner_id,
        payload=payload,
    )
    outbox = SyncOutbox(
        id=outbox_id,
        owner_id=owner_id,
        topic=topic,
        event_key=event_key,
        event_type=event_type,
        payload=envelope.model_dump(mode="json"),
        correlation_id=correlation_id,
    )
    session.add(outbox)
    await session.flush()
    return outbox


async def add_domain_change(
    session: AsyncSession,
    settings: AppSettings,
    *,
    owner_id: UUID,
    entity_type: str,
    entity_id: UUID,
    operation: str,
    server_version: int,
    payload: dict[str, Any],
    correlation_id: str,
) -> SyncChange:
    await lock_owner(session, owner_id)
    change = SyncChange(
        owner_id=owner_id,
        entity_type=entity_type,
        entity_id=entity_id,
        operation=operation,
        entity_version=server_version,
        payload=payload,
        correlation_id=correlation_id,
    )
    session.add(change)
    await session.flush()
    event_payload = DomainChangePayload(
        cursor=change.cursor,
        entity_type=entity_type,
        entity_id=entity_id,
        operation=operation,
        server_version=server_version,
        payload=payload,
    ).model_dump(mode="json")
    await add_outbox_event(
        session,
        owner_id=owner_id,
        topic=settings.kafka_domain_changes_topic,
        event_key=str(owner_id),
        event_type="domain.change",
        payload=event_payload,
        correlation_id=correlation_id,
        causation_id=change.id,
    )
    cursor = CursorCodec(settings.cursor_signing_key.get_secret_value()).encode(change.cursor)
    await add_realtime_event(
        session,
        owner_id=owner_id,
        event_type="sync.change.available",
        payload={"cursor": cursor},
        correlation_id=correlation_id,
    )
    return change


async def add_realtime_event(
    session: AsyncSession,
    *,
    owner_id: UUID,
    event_type: str,
    payload: dict[str, Any],
    correlation_id: str,
) -> RealtimeEvent:
    await lock_owner(session, owner_id)
    event = RealtimeEvent(
        owner_id=owner_id,
        event_type=event_type,
        payload=payload,
        correlation_id=correlation_id,
    )
    session.add(event)
    await session.flush()
    return event
