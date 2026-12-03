from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class APIModel(BaseModel):
    model_config = ConfigDict(extra="forbid", from_attributes=True)


def _utc(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("Timestamp must include a UTC offset")
    return value.astimezone(UTC)


class VersionedRead(APIModel):
    id: UUID
    server_version: int
    created_at: datetime
    updated_at: datetime
    deleted_at: datetime | None = None


class UserProfileRead(VersionedRead):
    subject: str
    locale: str
    timezone: str
    cloud_settings: dict[str, Any]
    entitlement: str


class UserClaimsRead(APIModel):
    name: str | None = None
    email: str | None = None
    preferred_username: str | None = None
    picture: str | None = None
    email_verified: bool | None = None


class UsageMetricRead(APIModel):
    unit: Literal["bytes", "tokens"]
    used: int = Field(ge=0)
    limit: int | None = Field(default=None, ge=0)
    remaining: int | None = Field(default=None, ge=0)
    available: bool
    reason: str | None = None


class UsageRead(APIModel):
    entitlement: str
    period_start: datetime
    period_end: datetime
    audio: UsageMetricRead
    summary: UsageMetricRead
    tokens_used: int = Field(ge=0)
    tokens_limit: int | None = Field(default=None, ge=0)
    tokens_remaining: int | None = Field(default=None, ge=0)


class MeRead(UserProfileRead):
    claims: UserClaimsRead
    usage: UsageRead


class UserSettingsPatch(APIModel):
    locale: str | None = Field(default=None, min_length=2, max_length=32)
    timezone: str | None = Field(default=None, min_length=1, max_length=64)
    cloud_settings: dict[str, Any] | None = None
    base_version: int = Field(ge=1)


class DeviceCreate(APIModel):
    id: UUID | None = None
    installation_id: str = Field(min_length=1, max_length=255)
    name: str = Field(min_length=1, max_length=255)
    platform: str = Field(min_length=1, max_length=64)
    app_version: str = Field(min_length=1, max_length=64)

    @field_validator("installation_id", "name", "platform", "app_version")
    @classmethod
    def strip_text(cls, value: str) -> str:
        return value.strip()


class DeviceRead(VersionedRead):
    installation_id: str
    name: str
    platform: str
    app_version: str
    last_seen_at: datetime
    revoked_at: datetime | None


class DialogCreate(APIModel):
    id: UUID | None = None
    title: str = Field(min_length=1, max_length=500)
    origin_device_id: UUID | None = None
    started_at: datetime

    _validate_started_at = field_validator("started_at")(_utc)

    @field_validator("title")
    @classmethod
    def strip_title(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Title cannot be empty")
        return value


class DialogPatch(APIModel):
    title: str = Field(min_length=1, max_length=500)
    base_version: int = Field(ge=1)

    @field_validator("title")
    @classmethod
    def strip_title(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Title cannot be empty")
        return value


class DialogRead(VersionedRead):
    title: str
    origin_device_id: UUID | None
    started_at: datetime


class UtteranceCreate(APIModel):
    id: UUID | None = None
    source: Literal["self", "remote"]
    sequence_no: int = Field(ge=0)
    device_name: str | None = Field(default=None, max_length=255)
    speaker_id: UUID | None = None
    started_at: datetime
    ended_at: datetime
    recognized_at: datetime | None = None
    language: str | None = Field(default=None, max_length=32)
    language_probability: float | None = Field(default=None, ge=0, le=1)
    text: str = Field(max_length=200_000)

    _validate_started_at = field_validator("started_at")(_utc)
    _validate_ended_at = field_validator("ended_at")(_utc)
    _validate_recognized_at = field_validator("recognized_at")(
        lambda value: None if value is None else _utc(value)
    )

    @model_validator(mode="after")
    def validate_interval(self) -> UtteranceCreate:
        if self.ended_at < self.started_at:
            raise ValueError("ended_at must not precede started_at")
        return self


class UtteranceRead(VersionedRead):
    dialog_id: UUID
    source: Literal["self", "remote"]
    sequence_no: int
    device_name: str | None
    speaker_id: UUID | None
    started_at: datetime
    ended_at: datetime
    recognized_at: datetime
    language: str | None
    language_probability: float | None
    text: str
    duration_ms: int
    transcription_session_id: UUID | None
    audio_chunk_id: UUID | None


class SpeakerCreate(APIModel):
    id: UUID | None = None
    display_name: str = Field(min_length=1, max_length=255)

    @field_validator("display_name")
    @classmethod
    def strip_name(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Speaker name cannot be empty")
        return value


class SpeakerPatch(APIModel):
    display_name: str = Field(min_length=1, max_length=255)
    base_version: int = Field(ge=1)

    @field_validator("display_name")
    @classmethod
    def strip_name(cls, value: str) -> str:
        return SpeakerCreate.strip_name(value)


class SpeakerMerge(APIModel):
    source_ids: list[UUID] = Field(min_length=1, max_length=100)
    target_id: UUID

    @model_validator(mode="after")
    def validate_sources(self) -> SpeakerMerge:
        if self.target_id in self.source_ids:
            raise ValueError("target_id cannot also be a source_id")
        if len(self.source_ids) != len(set(self.source_ids)):
            raise ValueError("source_ids must be unique")
        return self


class SpeakerRead(VersionedRead):
    display_name: str
    canonical_speaker_id: UUID | None


class SummaryCreate(APIModel):
    id: UUID | None = None
    model: str = Field(min_length=1, max_length=255)
    model_label: str = Field(min_length=1, max_length=255)
    prompt_version: str = Field(min_length=1, max_length=64)
    text: str = Field(min_length=1, max_length=500_000)
    source_utterance_count: int = Field(ge=0)
    completed_at: datetime

    _validate_completed_at = field_validator("completed_at")(_utc)


class SummaryRead(VersionedRead):
    dialog_id: UUID
    model: str
    model_label: str
    prompt_version: str
    text: str
    source_utterance_count: int
    completed_at: datetime


class SummaryJobCreate(APIModel):
    transcript: str = Field(min_length=1, max_length=2_000_000)
    source_utterance_count: int | None = Field(default=None, ge=0)
    language: str | None = Field(default=None, min_length=2, max_length=32)
    model_label: str | None = Field(default=None, min_length=1, max_length=255)
    prompt_version: str | None = Field(default=None, min_length=1, max_length=64)

    @field_validator("transcript")
    @classmethod
    def non_blank_transcript(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Transcript cannot be blank")
        return value


class VoiceprintConsentCreate(APIModel):
    policy_version: str = Field(min_length=1, max_length=64)
    evidence: dict[str, Any]
    legal_basis_confirmed: Literal[True]


class VoiceprintConsentRead(VersionedRead):
    policy_version: str
    granted_at: datetime
    withdrawn_at: datetime | None
    evidence: dict[str, Any]


class VoiceprintCreate(APIModel):
    id: UUID | None = None
    model: str = Field(min_length=1, max_length=255)
    model_version: str = Field(min_length=1, max_length=255)
    vector: list[float] = Field(min_length=1, max_length=8192)
    quality: dict[str, Any] = Field(default_factory=dict)
    source_utterance_id: UUID | None = None

    @field_validator("vector")
    @classmethod
    def finite_vector(cls, value: list[float]) -> list[float]:
        if any(item != item or item in {float("inf"), float("-inf")} for item in value):
            raise ValueError("Voiceprint vector values must be finite")
        return value


class VoiceprintRead(VersionedRead):
    speaker_id: UUID | None = None
    utterance_id: UUID | None = None
    model: str
    model_version: str
    vector: list[float]
    quality: dict[str, Any]
    source_utterance_id: UUID | None = None


class SearchResults(APIModel):
    items: list[UtteranceRead]
    total: int
