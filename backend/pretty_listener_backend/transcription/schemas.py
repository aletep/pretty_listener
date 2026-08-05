from __future__ import annotations

from datetime import UTC, datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class TranscriptionModel(BaseModel):
    model_config = ConfigDict(extra="forbid", from_attributes=True)


def utc_timestamp(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("Timestamp must include a UTC offset")
    return value.astimezone(UTC)


class SessionCreate(TranscriptionModel):
    dialog_id: UUID
    kind: Literal["live", "media_file"]
    task_type: str = Field(default="transcription", min_length=1, max_length=64)
    language: str | None = Field(default=None, max_length=32)


class SessionRead(TranscriptionModel):
    id: UUID
    dialog_id: UUID
    kind: str
    task_type: str
    language: str | None
    state: str
    server_version: int
    accepted_chunks: int
    completed_chunks: int
    failed_chunks: int
    empty_chunks: int
    pending_chunks: int
    created_at: datetime
    updated_at: datetime
    finished_upload_at: datetime | None
    terminal_at: datetime | None


class ChunkPrepare(TranscriptionModel):
    id: UUID | None = None
    sequence_no: int = Field(ge=0)
    source: Literal["self", "remote"]
    device_name: str | None = Field(default=None, max_length=255)
    audio_started_at: datetime
    audio_ended_at: datetime
    speaker_id: UUID | None = None
    local_cluster_id: int | None = None
    codec: Literal["wav", "flac", "pcm"]
    content_type: str = Field(min_length=1, max_length=255)
    sample_rate: int = Field(ge=8000, le=192000)
    channels: int = Field(default=1, ge=1, le=2)
    expected_size_bytes: int | None = Field(default=None, ge=1)

    _started_utc = field_validator("audio_started_at")(utc_timestamp)
    _ended_utc = field_validator("audio_ended_at")(utc_timestamp)

    @model_validator(mode="after")
    def validate_interval(self) -> ChunkPrepare:
        if self.audio_ended_at < self.audio_started_at:
            raise ValueError("audio_ended_at must not precede audio_started_at")
        return self


class ChunkUploadComplete(TranscriptionModel):
    sha256: str = Field(pattern=r"^[0-9a-fA-F]{64}$")
    size_bytes: int = Field(ge=1)


class ChunkRead(TranscriptionModel):
    id: UUID
    session_id: UUID
    sequence_no: int
    source: str
    device_name: str | None
    audio_started_at: datetime
    audio_ended_at: datetime
    codec: str
    content_type: str
    sample_rate: int
    channels: int
    sha256: str | None
    size_bytes: int | None
    state: str
    generation: int
    expires_at: datetime
    uploaded_at: datetime | None
    terminal_at: datetime | None


class ChunkPrepareResponse(TranscriptionModel):
    chunk: ChunkRead
    upload_url: str
    method: Literal["PUT"] = "PUT"
    headers: dict[str, str]
    expires_in: int


class SessionResults(TranscriptionModel):
    session_id: UUID
    items: list[dict[str, object]]


class CancelResponse(TranscriptionModel):
    session: SessionRead
    deleted_objects: int
    cleanup_queued: int
