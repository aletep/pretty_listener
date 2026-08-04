from __future__ import annotations

from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

EntityType = Literal[
    "user_profile",
    "device",
    "dialog",
    "utterance",
    "speaker",
    "speaker_voiceprint",
    "utterance_voiceprint",
    "voiceprint_consent",
    "dialog_summary",
]
MutationOperation = Literal["create", "upsert", "update", "delete", "merge"]


class SyncModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SyncMutation(SyncModel):
    operation_id: UUID
    entity_type: EntityType
    entity_id: UUID
    operation: MutationOperation
    base_version: int | None = Field(default=None, ge=1)
    payload: dict[str, Any] = Field(default_factory=dict)


class SyncPushRequest(SyncModel):
    device_id: UUID
    operations: list[SyncMutation] = Field(max_length=500)


class SyncOperationResult(SyncModel):
    operation_id: UUID
    status: Literal["applied", "duplicate", "conflict", "rejected"]
    entity_type: EntityType
    entity_id: UUID
    server_version: int | None = None
    entity: dict[str, Any] | None = None
    error: dict[str, Any] | None = None


class SyncPushResponse(SyncModel):
    results: list[SyncOperationResult]
    cursor: str


class ManifestItem(SyncModel):
    entity_type: EntityType
    entity_id: UUID
    server_version: int = Field(ge=0)
    deleted: bool = False


class BootstrapManifestRequest(SyncModel):
    device_id: UUID
    entities: list[ManifestItem] = Field(default_factory=list, max_length=50_000)


class BootstrapManifestResponse(SyncModel):
    cursor: str
    upload_required: list[ManifestItem]
    download_required: list[ManifestItem]
    max_batch_size: int = 500


class BootstrapPushRequest(SyncPushRequest):
    bootstrap_id: UUID | None = None


class SyncChangeRead(SyncModel):
    cursor: str
    entity_type: EntityType
    entity_id: UUID
    operation: Literal["upsert", "delete", "merge"]
    server_version: int
    payload: dict[str, Any]


class SyncChangesResponse(SyncModel):
    changes: list[SyncChangeRead]
    next_cursor: str
    has_more: bool


class BootstrapPullResponse(SyncModel):
    items: list[SyncChangeRead]
    next_page_token: str | None
    cursor: str


class SpeakerMergePayload(SyncModel):
    source_ids: list[UUID] = Field(min_length=1, max_length=100)
    target_id: UUID

    @model_validator(mode="after")
    def validate_target(self) -> SpeakerMergePayload:
        if self.target_id in self.source_ids:
            raise ValueError("target_id cannot be a source")
        return self
