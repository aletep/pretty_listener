from __future__ import annotations

from datetime import datetime
from typing import Any, Generic, Literal, TypeVar
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from pretty_listener_backend.db.base import utc_now
from pretty_listener_backend.ids import new_uuid7

PayloadT = TypeVar("PayloadT")


class EventEnvelope(BaseModel, Generic[PayloadT]):
    model_config = ConfigDict(extra="forbid")

    event_id: UUID = Field(default_factory=new_uuid7)
    event_type: str
    schema_version: Literal[1] = 1
    occurred_at: datetime = Field(default_factory=utc_now)
    correlation_id: str
    causation_id: UUID | None = None
    owner_id: UUID
    producer: str = "pretty-listener-backend"
    payload: PayloadT


class ChunkQueuedPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    session_id: UUID
    chunk_id: UUID
    sequence_no: int
    source: Literal["self", "remote"]
    device_name: str | None = None
    audio_started_at: datetime
    audio_ended_at: datetime
    speaker_id: UUID | None = None
    local_cluster_id: int | None = None
    codec: str
    sample_rate: int
    channels: int
    sha256: str
    size_bytes: int
    object_key: str
    generation: int


class DomainChangePayload(BaseModel):
    cursor: int
    entity_type: str
    entity_id: UUID
    operation: str
    server_version: int
    payload: dict[str, Any]
