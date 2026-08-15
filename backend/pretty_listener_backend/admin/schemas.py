from __future__ import annotations

from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator


class AdminModel(BaseModel):
    model_config = ConfigDict(extra="forbid", from_attributes=True)


class ProviderConfigCreate(AdminModel):
    name: str = Field(min_length=1, max_length=255)
    adapter: Literal["mock", "openai_compatible"]
    endpoint: str | None = Field(default=None, max_length=1000)
    model: str | None = Field(default=None, max_length=255)
    capabilities: dict[str, Any] = Field(default_factory=dict)
    enabled: bool = True
    secret_namespace: str | None = Field(default=None, pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,254}$")
    secret_name: str | None = Field(default=None, pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,254}$")
    secret_key: str | None = Field(default=None, pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,254}$")

    @model_validator(mode="after")
    def validate_secret_reference(self) -> ProviderConfigCreate:
        values = (self.secret_namespace, self.secret_name, self.secret_key)
        if any(values) and not all(values):
            raise ValueError("A secret reference requires namespace, name, and key")
        if self.adapter == "openai_compatible" and (not self.endpoint or not self.model):
            raise ValueError("OpenAI-compatible providers require endpoint and model")
        return self


class ProviderConfigPatch(AdminModel):
    base_version: int = Field(ge=1)
    name: str | None = Field(default=None, min_length=1, max_length=255)
    endpoint: str | None = Field(default=None, max_length=1000)
    model: str | None = Field(default=None, max_length=255)
    capabilities: dict[str, Any] | None = None
    enabled: bool | None = None
    secret_namespace: str | None = Field(default=None, pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,254}$")
    secret_name: str | None = Field(default=None, pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,254}$")
    secret_key: str | None = Field(default=None, pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,254}$")


class ProviderConfigRead(AdminModel):
    id: UUID
    name: str
    adapter: str
    endpoint: str | None
    model: str | None
    capabilities: dict[str, Any]
    enabled: bool
    secret_namespace: str | None
    secret_name: str | None
    secret_key: str | None
    server_version: int
    created_at: datetime
    updated_at: datetime


class ProviderRouteCreate(AdminModel):
    name: str = Field(min_length=1, max_length=255)
    provider_config_id: UUID
    enabled: bool = True
    priority: int = Field(default=100, ge=0, le=100_000)
    weight: int = Field(default=100, ge=1, le=100_000)
    languages: list[str] = Field(default_factory=list, max_length=500)
    task_types: list[str] = Field(default_factory=list, max_length=100)
    timeout_seconds: float = Field(default=60, gt=0, le=3600)
    max_attempts: int = Field(default=2, ge=1, le=20)
    constraints: dict[str, Any] = Field(default_factory=dict)


class ProviderRoutePatch(AdminModel):
    base_version: int = Field(ge=1)
    enabled: bool | None = None
    priority: int | None = Field(default=None, ge=0, le=100_000)
    weight: int | None = Field(default=None, ge=1, le=100_000)
    languages: list[str] | None = Field(default=None, max_length=500)
    task_types: list[str] | None = Field(default=None, max_length=100)
    timeout_seconds: float | None = Field(default=None, gt=0, le=3600)
    max_attempts: int | None = Field(default=None, ge=1, le=20)
    constraints: dict[str, Any] | None = None


class ProviderRouteRead(AdminModel):
    id: UUID
    name: str
    provider_config_id: UUID
    enabled: bool
    priority: int
    weight: int
    languages: list[str]
    task_types: list[str]
    timeout_seconds: float
    max_attempts: int
    constraints: dict[str, Any]
    server_version: int
    created_at: datetime
    updated_at: datetime


class ProviderHealthRead(AdminModel):
    provider_id: UUID
    provider_name: str
    healthy: bool
    latency_ms: int | None
    detail: str | None


class AdminJobRead(AdminModel):
    id: UUID
    owner_id: UUID
    dialog_id: UUID
    kind: str
    task_type: str
    language: str | None
    state: str
    accepted_chunks: int
    completed_chunks: int
    failed_chunks: int
    empty_chunks: int
    created_at: datetime
    updated_at: datetime
    terminal_at: datetime | None


class AuditEventRead(AdminModel):
    id: UUID
    actor_subject: str
    actor_roles: list[str]
    action: str
    target_type: str
    target_id: str | None
    before: dict[str, Any] | None
    after: dict[str, Any] | None
    request_id: str
    correlation_id: str
    created_at: datetime


class RetryJobRequest(AdminModel):
    chunk_ids: list[UUID] | None = Field(default=None, max_length=500)


class RetryJobResponse(AdminModel):
    job: AdminJobRead
    queued_chunk_ids: list[UUID]
    reupload_required_chunk_ids: list[UUID]
