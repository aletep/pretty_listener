from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from pretty_listener_backend.ids import new_uuid7

from .base import Base, TimestampMixin, UUIDPrimaryKeyMixin, VersionedMixin, utc_now

JSON_TYPE = JSON().with_variant(JSONB(), "postgresql")
CURSOR_TYPE = BigInteger().with_variant(Integer(), "sqlite")


class OwnedMixin:
    owner_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("user_profile.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )


class UserProfile(UUIDPrimaryKeyMixin, VersionedMixin, Base):
    __tablename__ = "user_profile"

    subject: Mapped[str] = mapped_column(String(255), unique=True, nullable=False)
    locale: Mapped[str] = mapped_column(String(32), default="en", nullable=False)
    timezone: Mapped[str] = mapped_column(String(64), default="UTC", nullable=False)
    cloud_settings: Mapped[dict[str, Any]] = mapped_column(JSON_TYPE, default=dict, nullable=False)
    entitlement: Mapped[str] = mapped_column(String(32), default="free", nullable=False)


class Device(UUIDPrimaryKeyMixin, OwnedMixin, VersionedMixin, Base):
    __tablename__ = "device"
    __table_args__ = (
        UniqueConstraint("owner_id", "installation_id"),
        Index("ix_device_owner_active", "owner_id", "revoked_at"),
    )

    installation_id: Mapped[str] = mapped_column(String(255), nullable=False)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    platform: Mapped[str] = mapped_column(String(64), nullable=False)
    app_version: Mapped[str] = mapped_column(String(64), nullable=False)
    last_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, nullable=False
    )
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    pull_cursor: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)


class Dialog(UUIDPrimaryKeyMixin, OwnedMixin, VersionedMixin, Base):
    __tablename__ = "dialog"
    __table_args__ = (
        Index("ix_dialog_owner_updated", "owner_id", "updated_at"),
        Index("ix_dialog_owner_deleted", "owner_id", "deleted_at"),
    )

    title: Mapped[str] = mapped_column(String(500), nullable=False)
    origin_device_id: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("device.id", ondelete="SET NULL")
    )
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class Speaker(UUIDPrimaryKeyMixin, OwnedMixin, VersionedMixin, Base):
    __tablename__ = "speaker"
    __table_args__ = (Index("ix_speaker_owner_canonical", "owner_id", "canonical_speaker_id"),)

    display_name: Mapped[str] = mapped_column(String(255), nullable=False)
    canonical_speaker_id: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("speaker.id", ondelete="SET NULL")
    )


class Utterance(UUIDPrimaryKeyMixin, OwnedMixin, VersionedMixin, Base):
    __tablename__ = "utterance"
    __table_args__ = (
        UniqueConstraint("audio_chunk_id"),
        Index(
            "ix_utterance_dialog_order",
            "owner_id",
            "dialog_id",
            "started_at",
            "sequence_no",
            "id",
        ),
        Index("ix_utterance_dialog_text", "owner_id", "dialog_id"),
    )

    dialog_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("dialog.id", ondelete="CASCADE"), nullable=False
    )
    source: Mapped[str] = mapped_column(String(16), nullable=False)
    sequence_no: Mapped[int] = mapped_column(Integer, nullable=False)
    device_name: Mapped[str | None] = mapped_column(String(255))
    speaker_id: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("speaker.id", ondelete="SET NULL")
    )
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    ended_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    recognized_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    language: Mapped[str | None] = mapped_column(String(32))
    language_probability: Mapped[float | None] = mapped_column(Float)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    duration_ms: Mapped[int] = mapped_column(Integer, nullable=False)
    transcription_session_id: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("transcription_session.id", ondelete="SET NULL")
    )
    audio_chunk_id: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("audio_chunk.id", ondelete="SET NULL")
    )


class SpeakerVoiceprint(UUIDPrimaryKeyMixin, OwnedMixin, VersionedMixin, Base):
    __tablename__ = "speaker_voiceprint"
    __table_args__ = (
        Index("ix_speaker_voiceprint_owner_speaker", "owner_id", "speaker_id"),
        UniqueConstraint("owner_id", "speaker_id", "model", "model_version", "source_utterance_id"),
    )

    speaker_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("speaker.id", ondelete="CASCADE"), nullable=False
    )
    model: Mapped[str] = mapped_column(String(255), nullable=False)
    model_version: Mapped[str] = mapped_column(String(255), nullable=False)
    encrypted_vector: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    encryption_nonce: Mapped[bytes] = mapped_column(LargeBinary(12), nullable=False)
    quality: Mapped[dict[str, Any]] = mapped_column(JSON_TYPE, default=dict, nullable=False)
    source_utterance_id: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("utterance.id", ondelete="SET NULL")
    )


class UtteranceVoiceprint(UUIDPrimaryKeyMixin, OwnedMixin, VersionedMixin, Base):
    __tablename__ = "utterance_voiceprint"
    __table_args__ = (
        UniqueConstraint("owner_id", "utterance_id", "model", "model_version"),
        Index("ix_utterance_voiceprint_owner_utterance", "owner_id", "utterance_id"),
    )

    utterance_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("utterance.id", ondelete="CASCADE"), nullable=False
    )
    model: Mapped[str] = mapped_column(String(255), nullable=False)
    model_version: Mapped[str] = mapped_column(String(255), nullable=False)
    encrypted_vector: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    encryption_nonce: Mapped[bytes] = mapped_column(LargeBinary(12), nullable=False)
    quality: Mapped[dict[str, Any]] = mapped_column(JSON_TYPE, default=dict, nullable=False)


class VoiceprintConsent(UUIDPrimaryKeyMixin, OwnedMixin, VersionedMixin, Base):
    __tablename__ = "voiceprint_consent"
    __table_args__ = (
        Index("ix_voiceprint_consent_owner_active", "owner_id", "withdrawn_at"),
        Index(
            "uq_voiceprint_consent_owner_active",
            "owner_id",
            unique=True,
            postgresql_where=text("withdrawn_at IS NULL AND deleted_at IS NULL"),
            sqlite_where=text("withdrawn_at IS NULL AND deleted_at IS NULL"),
        ),
    )

    policy_version: Mapped[str] = mapped_column(String(64), nullable=False)
    granted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    withdrawn_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    evidence: Mapped[dict[str, Any]] = mapped_column(JSON_TYPE, default=dict, nullable=False)


class DialogSummary(UUIDPrimaryKeyMixin, OwnedMixin, VersionedMixin, Base):
    __tablename__ = "dialog_summary"
    __table_args__ = (
        Index("ix_dialog_summary_owner_dialog", "owner_id", "dialog_id", "created_at"),
        UniqueConstraint(
            "owner_id",
            "idempotency_key",
            name="uq_dialog_summary_owner_idempotency_key",
        ),
    )

    dialog_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("dialog.id", ondelete="CASCADE"), nullable=False
    )
    model: Mapped[str] = mapped_column(String(255), nullable=False)
    model_label: Mapped[str] = mapped_column(String(255), nullable=False)
    prompt_version: Mapped[str] = mapped_column(String(64), nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    source_utterance_count: Mapped[int] = mapped_column(Integer, nullable=False)
    completed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    idempotency_key: Mapped[str | None] = mapped_column(String(255))
    request_sha256: Mapped[str | None] = mapped_column(String(64))


class SyncChange(UUIDPrimaryKeyMixin, OwnedMixin, TimestampMixin, Base):
    __tablename__ = "sync_change"
    __table_args__ = (Index("ix_sync_change_owner_cursor", "owner_id", "cursor"),)

    cursor: Mapped[int] = mapped_column(CURSOR_TYPE, primary_key=True, autoincrement=True)
    id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), default=new_uuid7, nullable=False, unique=True
    )
    entity_type: Mapped[str] = mapped_column(String(64), nullable=False)
    entity_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    operation: Mapped[str] = mapped_column(String(32), nullable=False)
    entity_version: Mapped[int] = mapped_column(Integer, nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON_TYPE, default=dict, nullable=False)
    correlation_id: Mapped[str] = mapped_column(String(128), nullable=False)


class SyncOperation(UUIDPrimaryKeyMixin, OwnedMixin, TimestampMixin, Base):
    __tablename__ = "sync_operation"
    __table_args__ = (UniqueConstraint("owner_id", "operation_id"),)

    operation_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    device_id: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("device.id", ondelete="SET NULL")
    )
    entity_type: Mapped[str] = mapped_column(String(64), nullable=False)
    entity_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    operation: Mapped[str] = mapped_column(String(32), nullable=False)
    result: Mapped[dict[str, Any]] = mapped_column(JSON_TYPE, nullable=False)


class SyncOutbox(UUIDPrimaryKeyMixin, OwnedMixin, TimestampMixin, Base):
    __tablename__ = "sync_outbox"
    __table_args__ = (Index("ix_sync_outbox_unpublished", "published_at", "created_at"),)

    topic: Mapped[str] = mapped_column(String(255), nullable=False)
    event_key: Mapped[str] = mapped_column(String(255), nullable=False)
    event_type: Mapped[str] = mapped_column(String(255), nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON_TYPE, nullable=False)
    correlation_id: Mapped[str] = mapped_column(String(128), nullable=False)
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    publish_attempts: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    last_error: Mapped[str | None] = mapped_column(String(1000))


class TranscriptionSession(UUIDPrimaryKeyMixin, OwnedMixin, VersionedMixin, Base):
    __tablename__ = "transcription_session"
    __table_args__ = (Index("ix_transcription_session_owner_state", "owner_id", "state"),)

    dialog_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("dialog.id", ondelete="CASCADE"), nullable=False
    )
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    task_type: Mapped[str] = mapped_column(String(64), default="transcription", nullable=False)
    language: Mapped[str | None] = mapped_column(String(32))
    state: Mapped[str] = mapped_column(String(32), default="accepting", nullable=False)
    provider_route_id: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("provider_route.id", ondelete="SET NULL")
    )
    correlation_id: Mapped[str] = mapped_column(String(128), nullable=False)
    accepted_chunks: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    completed_chunks: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    failed_chunks: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    empty_chunks: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    finished_upload_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    terminal_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class AudioChunk(UUIDPrimaryKeyMixin, OwnedMixin, VersionedMixin, Base):
    __tablename__ = "audio_chunk"
    __table_args__ = (
        UniqueConstraint("session_id", "sequence_no"),
        Index("ix_audio_chunk_owner_session_state", "owner_id", "session_id", "state"),
        Index("ix_audio_chunk_expiry", "expires_at"),
    )

    session_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("transcription_session.id", ondelete="CASCADE"),
        nullable=False,
    )
    sequence_no: Mapped[int] = mapped_column(Integer, nullable=False)
    source: Mapped[str] = mapped_column(String(16), nullable=False)
    device_name: Mapped[str | None] = mapped_column(String(255))
    audio_started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    audio_ended_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    speaker_id: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("speaker.id", ondelete="SET NULL")
    )
    local_cluster_id: Mapped[int | None] = mapped_column(Integer)
    codec: Mapped[str] = mapped_column(String(32), nullable=False)
    content_type: Mapped[str] = mapped_column(String(255), nullable=False)
    sample_rate: Mapped[int] = mapped_column(Integer, nullable=False)
    channels: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    object_key: Mapped[str] = mapped_column(String(1024), unique=True, nullable=False)
    sha256: Mapped[str | None] = mapped_column(String(64))
    size_bytes: Mapped[int | None] = mapped_column(BigInteger)
    state: Mapped[str] = mapped_column(String(32), default="prepared", nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    uploaded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    terminal_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    generation: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    processing_event_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    processing_token: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    processing_lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ObjectCleanupTask(UUIDPrimaryKeyMixin, OwnedMixin, TimestampMixin, Base):
    __tablename__ = "object_cleanup_task"
    __table_args__ = (
        UniqueConstraint("chunk_id", "generation"),
        Index("ix_object_cleanup_task_due", "state", "next_attempt_at"),
    )

    chunk_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("audio_chunk.id", ondelete="CASCADE"), nullable=False
    )
    generation: Mapped[int] = mapped_column(Integer, nullable=False)
    object_key: Mapped[str] = mapped_column(String(1024), nullable=False)
    reason: Mapped[str] = mapped_column(String(64), nullable=False)
    state: Mapped[str] = mapped_column(String(32), default="pending", nullable=False)
    attempts: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    next_attempt_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, nullable=False
    )
    lease_token: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error: Mapped[str | None] = mapped_column(String(1000))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class TranscriptionAttempt(UUIDPrimaryKeyMixin, OwnedMixin, TimestampMixin, Base):
    __tablename__ = "transcription_attempt"
    __table_args__ = (
        UniqueConstraint("chunk_id", "generation", "attempt_no"),
        Index("ix_transcription_attempt_chunk", "chunk_id", "generation"),
    )

    chunk_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("audio_chunk.id", ondelete="CASCADE"), nullable=False
    )
    generation: Mapped[int] = mapped_column(Integer, nullable=False)
    attempt_no: Mapped[int] = mapped_column(Integer, nullable=False)
    provider_config_id: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("provider_config.id", ondelete="SET NULL")
    )
    provider_name: Mapped[str] = mapped_column(String(255), nullable=False)
    model: Mapped[str | None] = mapped_column(String(255))
    state: Mapped[str] = mapped_column(String(32), nullable=False)
    latency_ms: Mapped[int | None] = mapped_column(Integer)
    error_class: Mapped[str | None] = mapped_column(String(255))
    error_message: Mapped[str | None] = mapped_column(String(1000))
    provider_request_id: Mapped[str | None] = mapped_column(String(255))
    usage: Mapped[dict[str, Any]] = mapped_column(JSON_TYPE, default=dict, nullable=False)
    estimated_cost: Mapped[Decimal | None] = mapped_column(Numeric(16, 6))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ProviderConfig(UUIDPrimaryKeyMixin, VersionedMixin, Base):
    __tablename__ = "provider_config"
    __table_args__ = (UniqueConstraint("name"),)

    name: Mapped[str] = mapped_column(String(255), nullable=False)
    adapter: Mapped[str] = mapped_column(String(255), nullable=False)
    endpoint: Mapped[str | None] = mapped_column(String(1000))
    model: Mapped[str | None] = mapped_column(String(255))
    capabilities: Mapped[dict[str, Any]] = mapped_column(JSON_TYPE, default=dict, nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    secret_namespace: Mapped[str | None] = mapped_column(String(255))
    secret_name: Mapped[str | None] = mapped_column(String(255))
    secret_key: Mapped[str | None] = mapped_column(String(255))


class ProviderRoute(UUIDPrimaryKeyMixin, VersionedMixin, Base):
    __tablename__ = "provider_route"
    __table_args__ = (Index("ix_provider_route_enabled_priority", "enabled", "priority"),)

    name: Mapped[str] = mapped_column(String(255), unique=True, nullable=False)
    provider_config_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("provider_config.id", ondelete="CASCADE"), nullable=False
    )
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    priority: Mapped[int] = mapped_column(Integer, default=100, nullable=False)
    weight: Mapped[int] = mapped_column(Integer, default=100, nullable=False)
    languages: Mapped[list[str]] = mapped_column(JSON_TYPE, default=list, nullable=False)
    task_types: Mapped[list[str]] = mapped_column(JSON_TYPE, default=list, nullable=False)
    timeout_seconds: Mapped[float] = mapped_column(Float, default=60.0, nullable=False)
    max_attempts: Mapped[int] = mapped_column(Integer, default=2, nullable=False)
    constraints: Mapped[dict[str, Any]] = mapped_column(JSON_TYPE, default=dict, nullable=False)


class AuditEvent(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "audit_event"
    __table_args__ = (Index("ix_audit_event_created", "created_at"),)

    actor_subject: Mapped[str] = mapped_column(String(255), nullable=False)
    actor_roles: Mapped[list[str]] = mapped_column(JSON_TYPE, default=list, nullable=False)
    action: Mapped[str] = mapped_column(String(255), nullable=False)
    target_type: Mapped[str] = mapped_column(String(255), nullable=False)
    target_id: Mapped[str | None] = mapped_column(String(255))
    before: Mapped[dict[str, Any] | None] = mapped_column(JSON_TYPE)
    after: Mapped[dict[str, Any] | None] = mapped_column(JSON_TYPE)
    request_id: Mapped[str] = mapped_column(String(128), nullable=False)
    correlation_id: Mapped[str] = mapped_column(String(128), nullable=False)


class ProcessedEvent(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "processed_event"
    __table_args__ = (UniqueConstraint("consumer", "event_id"),)

    consumer: Mapped[str] = mapped_column(String(255), nullable=False)
    event_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    result: Mapped[dict[str, Any]] = mapped_column(JSON_TYPE, default=dict, nullable=False)


class RealtimeEvent(UUIDPrimaryKeyMixin, OwnedMixin, TimestampMixin, Base):
    __tablename__ = "realtime_event"
    __table_args__ = (Index("ix_realtime_event_owner_cursor", "owner_id", "cursor"),)

    cursor: Mapped[int] = mapped_column(CURSOR_TYPE, primary_key=True, autoincrement=True)
    id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), default=new_uuid7, nullable=False, unique=True
    )
    event_type: Mapped[str] = mapped_column(String(255), nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON_TYPE, default=dict, nullable=False)
    correlation_id: Mapped[str] = mapped_column(String(128), nullable=False)


class UsageLedger(UUIDPrimaryKeyMixin, OwnedMixin, TimestampMixin, Base):
    __tablename__ = "usage_ledger"
    __table_args__ = (Index("ix_usage_ledger_owner_created", "owner_id", "created_at"),)

    transcription_session_id: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("transcription_session.id", ondelete="SET NULL")
    )
    dialog_summary_id: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("dialog_summary.id", ondelete="SET NULL")
    )
    operation: Mapped[str] = mapped_column(String(32), default="transcription", nullable=False)
    provider_name: Mapped[str] = mapped_column(String(255), nullable=False)
    model: Mapped[str | None] = mapped_column(String(255))
    seconds: Mapped[float] = mapped_column(Float, default=0, nullable=False)
    requests: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    input_bytes: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    input_tokens: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    output_tokens: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    estimated_cost: Mapped[Decimal | None] = mapped_column(Numeric(16, 6))


__all__ = [
    "AudioChunk",
    "AuditEvent",
    "Device",
    "Dialog",
    "DialogSummary",
    "ObjectCleanupTask",
    "ProcessedEvent",
    "ProviderConfig",
    "ProviderRoute",
    "RealtimeEvent",
    "Speaker",
    "SpeakerVoiceprint",
    "SyncChange",
    "SyncOperation",
    "SyncOutbox",
    "TranscriptionAttempt",
    "TranscriptionSession",
    "UsageLedger",
    "UserProfile",
    "Utterance",
    "UtteranceVoiceprint",
    "VoiceprintConsent",
]
