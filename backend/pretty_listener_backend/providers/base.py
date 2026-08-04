from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class ProviderCapabilities(BaseModel):
    model_config = ConfigDict(extra="forbid")

    codecs: set[str] = Field(default_factory=lambda: {"wav", "flac", "pcm"})
    languages: set[str] = Field(default_factory=set)
    timestamps: bool = True
    diarization: bool = False
    max_duration_seconds: float = 3600
    streaming: bool = False
    batch: bool = True


class ProviderHealth(BaseModel):
    model_config = ConfigDict(extra="forbid")

    healthy: bool
    latency_ms: int | None = None
    detail: str | None = None


@dataclass(frozen=True)
class ProviderRequest:
    chunk_id: UUID
    sequence_no: int
    audio_bytes: bytes = field(repr=False)
    codec: str
    sample_rate: int
    channels: int
    language: str | None
    task_type: str
    content_type: str


class ProviderSegment(BaseModel):
    start_seconds: float = Field(ge=0)
    end_seconds: float = Field(ge=0)
    text: str
    confidence: float | None = Field(default=None, ge=0, le=1)


class ProviderResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str
    language: str | None = None
    confidence: float | None = Field(default=None, ge=0, le=1)
    segments: list[ProviderSegment] = Field(default_factory=list)
    usage: dict[str, float | int | str] = Field(default_factory=dict)
    provider_request_id: str | None = None
    raw_response_reference: str | None = None


class SpeechToTextProvider(Protocol):
    def capabilities(self) -> ProviderCapabilities: ...

    async def healthcheck(self) -> ProviderHealth: ...

    async def transcribe(self, request: ProviderRequest) -> ProviderResult: ...

    async def cancel(self, provider_job_id: str) -> None: ...
