from __future__ import annotations

from functools import lru_cache
from typing import Literal

from pydantic import SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class AppSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=(".env", "backend/.env"),
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    app_name: str = "Pretty Listener Backend"
    app_version: str = "0.1.0"
    environment: Literal["development", "test", "staging", "production"] = "development"
    log_level: str = "INFO"
    auto_create_schema: bool = False

    database_url: str = (
        "postgresql+asyncpg://pretty_listener:pretty_listener@localhost:5432/pretty_listener"
    )
    database_pool_size: int = 10
    database_pool_timeout_seconds: float = 10.0

    auth_mode: Literal["keycloak", "development"] = "keycloak"
    auth_issuer: str = "http://localhost:8080/realms/pretty-listener"
    auth_audience: str = "pretty-listener-api"
    auth_jwks_url: str | None = None
    auth_jwks_cache_seconds: int = 300
    auth_clock_skew_seconds: int = 30

    cursor_signing_key: SecretStr = SecretStr("development-cursor-key-change-me")
    voiceprint_master_key: SecretStr | None = None

    object_storage_backend: Literal["s3", "memory"] = "s3"
    s3_endpoint_url: str = "http://localhost:9000"
    s3_public_endpoint_url: str | None = None
    s3_region: str = "us-east-1"
    s3_bucket: str = "pretty-listener-audio"
    s3_access_key: SecretStr = SecretStr("pretty_listener")
    s3_secret_key: SecretStr = SecretStr("pretty_listener_minio")
    upload_url_ttl_seconds: int = 900
    audio_retention_seconds: int = 86400
    max_audio_chunk_bytes: int = 25 * 1024 * 1024
    verify_uploaded_objects: bool = True

    event_bus_backend: Literal["kafka", "memory"] = "kafka"
    kafka_bootstrap_servers: str = "localhost:9092"
    kafka_client_id: str = "pretty-listener-api"
    kafka_consumer_group: str = "pretty-listener-transcription-workers"
    kafka_chunks_topic: str = "transcription.chunks.v1"
    kafka_domain_changes_topic: str = "domain.changes.v1"
    kafka_deadletter_topic: str = "transcription.deadletter.v1"

    redis_url: str = "redis://localhost:6379/0"
    redis_enabled: bool = True
    websocket_poll_seconds: float = 0.25
    provider_secret_prefix: str = "PL_PROVIDER_SECRET"

    @field_validator("database_url")
    @classmethod
    def normalize_database_url(cls, value: str) -> str:
        if value.startswith("postgres://"):
            return value.replace("postgres://", "postgresql+asyncpg://", 1)
        if value.startswith("postgresql://"):
            return value.replace("postgresql://", "postgresql+asyncpg://", 1)
        return value

    @model_validator(mode="after")
    def validate_secure_modes(self) -> AppSettings:
        if self.environment in {"staging", "production"} and self.auth_mode == "development":
            raise ValueError("AUTH_MODE=development is forbidden outside development/test")
        if self.environment == "production":
            if self.cursor_signing_key.get_secret_value().startswith("development-"):
                raise ValueError("CURSOR_SIGNING_KEY must be changed in production")
            if self.s3_secret_key.get_secret_value() == "pretty_listener_minio":
                raise ValueError("S3_SECRET_KEY must be changed in production")
        return self

    @property
    def resolved_jwks_url(self) -> str:
        return self.auth_jwks_url or f"{self.auth_issuer.rstrip('/')}/protocol/openid-connect/certs"


@lru_cache(maxsize=1)
def get_settings() -> AppSettings:
    return AppSettings()
