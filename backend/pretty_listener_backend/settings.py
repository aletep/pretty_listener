from __future__ import annotations

import base64
import binascii
import os
import re
from functools import lru_cache
from typing import Annotated, Literal
from urllib.parse import parse_qsl, urlsplit

from pydantic import BeforeValidator, Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict


def _split_csv(value: object) -> object:
    if isinstance(value, str):
        return [item.strip() for item in value.split(",") if item.strip()]
    return value


CsvList = Annotated[list[str], NoDecode, BeforeValidator(_split_csv)]


def _is_https_url(value: str) -> bool:
    parsed = urlsplit(value)
    return (
        parsed.scheme.lower() == "https"
        and parsed.hostname is not None
        and parsed.username is None
        and parsed.password is None
        and not parsed.query
        and not parsed.fragment
    )


def _is_https_origin(value: str) -> bool:
    parsed = urlsplit(value)
    return _is_https_url(value) and parsed.path in {"", "/"}


def _postgresql_tls_is_required(value: str) -> bool:
    parsed = urlsplit(value)
    if parsed.scheme.lower() != "postgresql+asyncpg" or parsed.hostname is None:
        return False
    query = {name.lower(): setting.lower() for name, setting in parse_qsl(parsed.query)}
    secure_values = {"1", "true", "require", "verify-ca", "verify-full"}
    return query.get("ssl", query.get("sslmode", "")) in secure_values


def _redis_tls_is_required(value: str) -> bool:
    parsed = urlsplit(value)
    if parsed.scheme.lower() != "rediss" or parsed.hostname is None:
        return False
    query = {name.lower(): setting.lower() for name, setting in parse_qsl(parsed.query)}
    certificate_requirement = query.get("ssl_cert_reqs", "required")
    return certificate_requirement not in {"0", "false", "none", "cert_none"}


def _is_base64_32_byte_key(value: SecretStr | None) -> bool:
    if value is None:
        return False
    try:
        decoded = base64.b64decode(value.get_secret_value(), validate=True)
    except (binascii.Error, ValueError):
        return False
    return len(decoded) == 32


def _is_release_placeholder(value: str) -> bool:
    normalized = value.strip().lower()
    markers = (
        "change_me",
        "change-me",
        "changeme",
        "replace_me",
        "replace-me",
        "example.invalid",
    )
    return not normalized or any(marker in normalized for marker in markers)


SECRET_REFERENCE_SEGMENT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,254}$")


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
    cors_allowed_origins: CsvList = []
    trusted_hosts: CsvList = ["localhost", "127.0.0.1", "testserver"]
    admin_allowed_hosts: CsvList = ["localhost", "127.0.0.1", "testserver"]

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
    cleanup_poll_seconds: float = 1.0
    cleanup_lease_seconds: int = 60
    cleanup_max_backoff_seconds: int = 300

    event_bus_backend: Literal["kafka", "memory"] = "kafka"
    kafka_bootstrap_servers: str = "localhost:9092"
    kafka_client_id: str = "pretty-listener-api"
    kafka_consumer_group: str = "pretty-listener-transcription-workers"
    kafka_max_poll_interval_seconds: int = 3900
    kafka_chunks_topic: str = "transcription.chunks.v1"
    kafka_domain_changes_topic: str = "domain.changes.v1"
    kafka_deadletter_topic: str = "transcription.deadletter.v1"
    kafka_security_protocol: Literal["PLAINTEXT", "SSL", "SASL_PLAINTEXT", "SASL_SSL"] = "PLAINTEXT"
    kafka_ssl_cafile: str | None = None
    kafka_ssl_certfile: str | None = None
    kafka_ssl_keyfile: str | None = None
    kafka_sasl_mechanism: str = "PLAIN"
    kafka_sasl_username: str | None = None
    kafka_sasl_password: SecretStr | None = None

    redis_url: str = "redis://localhost:6379/0"
    redis_enabled: bool = True
    websocket_poll_seconds: float = 0.25
    provider_secret_prefix: str = "PL_PROVIDER_SECRET"
    worker_claim_lease_seconds: int = 120
    worker_claim_poll_seconds: float = 0.05
    worker_claim_wait_seconds: int = 3600
    worker_claim_grace_seconds: int = 30
    rate_limit_requests_per_minute: int = Field(default=300, ge=1)
    rate_limit_anonymous_requests_per_minute: int = Field(default=60, ge=1)
    readiness_timeout_seconds: float = Field(default=3.0, gt=0, le=30)
    readiness_check_object_storage: bool = True
    readiness_check_transcription_provider: bool = True
    readiness_check_summary_provider: bool = True
    max_active_transcription_sessions: int = 20
    free_monthly_audio_bytes: int = 2 * 1024 * 1024 * 1024

    summary_provider: Literal["mock", "openai_compatible"] = "mock"
    summary_endpoint_url: str = "http://localhost:11434/v1"
    summary_model: str = "pretty-listener-summary"
    summary_model_label: str = "Pretty Listener Cloud"
    summary_api_key: SecretStr | None = None
    summary_timeout_seconds: float = Field(default=120.0, gt=0, le=3_600)
    summary_prompt_version: str = "desktop-full-transcript-v1"
    summary_max_transcript_chars: int = Field(default=1_000_000, ge=1, le=2_000_000)
    summary_max_output_tokens: int = Field(default=2_048, ge=1, le=100_000)
    free_monthly_summary_tokens: int = Field(default=250_000, ge=0)

    # Optional, idempotent first-deployment bootstrap. The API itself never
    # receives the provider credential: only this reference is persisted, and
    # ProviderRegistry resolves the matching environment variable at runtime.
    bootstrap_provider_enabled: bool = False
    bootstrap_provider_name: str = ""
    bootstrap_provider_endpoint: str = ""
    bootstrap_provider_model: str = ""
    bootstrap_provider_secret_namespace: str = ""
    bootstrap_provider_secret_name: str = ""
    bootstrap_provider_secret_key: str = ""
    bootstrap_route_name: str = ""
    bootstrap_route_priority: int = Field(default=100, ge=0, le=100_000)
    bootstrap_route_weight: int = Field(default=100, ge=1, le=100_000)
    bootstrap_route_timeout_seconds: float = Field(default=60, gt=0, le=3_600)
    bootstrap_route_max_attempts: int = Field(default=2, ge=1, le=20)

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
            if self.auto_create_schema:
                raise ValueError("AUTO_CREATE_SCHEMA is forbidden in production")
            cursor_key = self.cursor_signing_key.get_secret_value()
            if (
                len(cursor_key.encode("utf-8")) < 32
                or cursor_key.startswith("development-")
                or _is_release_placeholder(cursor_key)
                or cursor_key == "change-this-development-cursor-key"
            ):
                raise ValueError(
                    "CURSOR_SIGNING_KEY must be a production secret of at least 32 bytes"
                )
            if self.s3_secret_key.get_secret_value() == "pretty_listener_minio" or (
                _is_release_placeholder(self.s3_secret_key.get_secret_value())
            ):
                raise ValueError("S3_SECRET_KEY must be changed in production")
            if self.s3_access_key.get_secret_value() == "pretty_listener" or (
                _is_release_placeholder(self.s3_access_key.get_secret_value())
            ):
                raise ValueError("S3_ACCESS_KEY must be supplied by the production overlay")
            if _is_release_placeholder(self.s3_bucket):
                raise ValueError("S3_BUCKET must be supplied by the production overlay")
            if not _is_base64_32_byte_key(self.voiceprint_master_key):
                raise ValueError(
                    "VOICEPRINT_MASTER_KEY must be valid base64 for exactly 32 bytes in production"
                )
            if self.object_storage_backend != "s3":
                raise ValueError("Persistent S3 object storage is required in production")
            if self.event_bus_backend != "kafka":
                raise ValueError("The persistent Kafka event bus is required in production")
            if not self.redis_enabled:
                raise ValueError("Redis is required in production")
            if self.kafka_security_protocol in {"PLAINTEXT", "SASL_PLAINTEXT"}:
                raise ValueError("Kafka transport encryption is required in production")
            if not _redis_tls_is_required(self.redis_url):
                raise ValueError("Redis TLS is required in production")
            if not _is_https_url(self.s3_endpoint_url):
                raise ValueError("S3 TLS is required in production")
            if _is_release_placeholder(self.s3_endpoint_url):
                raise ValueError("S3_ENDPOINT_URL must be supplied by the production overlay")
            if not _is_https_url(self.s3_public_endpoint_url or self.s3_endpoint_url):
                raise ValueError("The public S3 endpoint must use HTTPS in production")
            if _is_release_placeholder(self.s3_public_endpoint_url or self.s3_endpoint_url):
                raise ValueError(
                    "S3_PUBLIC_ENDPOINT_URL must be supplied by the production overlay"
                )
            if not _is_https_url(self.auth_issuer):
                raise ValueError("The production authentication issuer must use HTTPS")
            if _is_release_placeholder(self.auth_issuer):
                raise ValueError("AUTH_ISSUER must be supplied by the production overlay")
            if not _is_https_url(self.resolved_jwks_url):
                raise ValueError("The production JWKS endpoint must use HTTPS")
            if _is_release_placeholder(self.resolved_jwks_url):
                raise ValueError("AUTH_JWKS_URL must be supplied by the production overlay")
            if self.summary_provider != "openai_compatible":
                raise ValueError("A remote summary provider is required in production")
            if not _is_https_url(self.summary_endpoint_url):
                raise ValueError("The production summary provider endpoint must use HTTPS")
            if _is_release_placeholder(self.summary_endpoint_url):
                raise ValueError("SUMMARY_ENDPOINT_URL must be supplied by the production overlay")
            if _is_release_placeholder(self.summary_model):
                raise ValueError("SUMMARY_MODEL must be configured in production")
            if self.summary_api_key is None or _is_release_placeholder(
                self.summary_api_key.get_secret_value()
            ):
                raise ValueError("SUMMARY_API_KEY must be configured in production")
            if not _postgresql_tls_is_required(self.database_url):
                raise ValueError("PostgreSQL with required TLS is required in production")
            if _is_release_placeholder(self.database_url):
                raise ValueError("DATABASE_URL must be supplied by the production secret")
            kafka_hosts = [part.strip() for part in self.kafka_bootstrap_servers.split(",")]
            if any(_is_release_placeholder(host) for host in kafka_hosts):
                raise ValueError(
                    "KAFKA_BOOTSTRAP_SERVERS must be supplied by the production overlay"
                )
            if _is_release_placeholder(self.redis_url):
                raise ValueError("REDIS_URL must be supplied by the production overlay")
            if _is_release_placeholder(self.auth_audience):
                raise ValueError("AUTH_AUDIENCE must be supplied by the production overlay")
            if self.kafka_security_protocol == "SASL_SSL":
                if not self.kafka_sasl_username or self.kafka_sasl_password is None:
                    raise ValueError("Kafka SASL credentials are required for SASL_SSL")
                if _is_release_placeholder(self.kafka_sasl_username) or _is_release_placeholder(
                    self.kafka_sasl_password.get_secret_value()
                ):
                    raise ValueError("Kafka SASL credentials must not be release placeholders")
            if not all(
                (
                    self.readiness_check_object_storage,
                    self.readiness_check_transcription_provider,
                    self.readiness_check_summary_provider,
                )
            ):
                raise ValueError("External dependency readiness checks are required in production")
            if not self.verify_uploaded_objects:
                raise ValueError("Uploaded object verification is required in production")
            if not self.cors_allowed_origins:
                raise ValueError("CORS_ALLOWED_ORIGINS must be configured in production")
            if "*" in self.cors_allowed_origins:
                raise ValueError("Wildcard CORS origins are forbidden in production")
            if any(not _is_https_origin(origin) for origin in self.cors_allowed_origins):
                raise ValueError("Production CORS origins must use HTTPS")
            if any(_is_release_placeholder(origin) for origin in self.cors_allowed_origins):
                raise ValueError("CORS_ALLOWED_ORIGINS must be supplied by the production overlay")
            if not self.trusted_hosts or "*" in self.trusted_hosts:
                raise ValueError("Explicit trusted hosts are required in production")
            if not self.admin_allowed_hosts or "*" in self.admin_allowed_hosts:
                raise ValueError("Explicit admin ingress hosts are required in production")
            if any(_is_release_placeholder(host) for host in self.trusted_hosts):
                raise ValueError("TRUSTED_HOSTS must be supplied by the production overlay")
            if any(_is_release_placeholder(host) for host in self.admin_allowed_hosts):
                raise ValueError("ADMIN_ALLOWED_HOSTS must be supplied by the production overlay")
        if self.bootstrap_provider_enabled:
            required_bootstrap_values = {
                "BOOTSTRAP_PROVIDER_NAME": self.bootstrap_provider_name,
                "BOOTSTRAP_PROVIDER_ENDPOINT": self.bootstrap_provider_endpoint,
                "BOOTSTRAP_PROVIDER_MODEL": self.bootstrap_provider_model,
                "BOOTSTRAP_PROVIDER_SECRET_NAMESPACE": self.bootstrap_provider_secret_namespace,
                "BOOTSTRAP_PROVIDER_SECRET_NAME": self.bootstrap_provider_secret_name,
                "BOOTSTRAP_PROVIDER_SECRET_KEY": self.bootstrap_provider_secret_key,
                "BOOTSTRAP_ROUTE_NAME": self.bootstrap_route_name,
            }
            missing = [
                name
                for name, value in required_bootstrap_values.items()
                if _is_release_placeholder(value)
            ]
            if missing:
                raise ValueError(
                    f"{', '.join(missing)} must be configured when provider bootstrap is enabled"
                )
            invalid_secret_references = [
                name
                for name, value in (
                    (
                        "BOOTSTRAP_PROVIDER_SECRET_NAMESPACE",
                        self.bootstrap_provider_secret_namespace,
                    ),
                    ("BOOTSTRAP_PROVIDER_SECRET_NAME", self.bootstrap_provider_secret_name),
                    ("BOOTSTRAP_PROVIDER_SECRET_KEY", self.bootstrap_provider_secret_key),
                )
                if SECRET_REFERENCE_SEGMENT.fullmatch(value) is None
            ]
            if invalid_secret_references:
                invalid_names = ", ".join(invalid_secret_references)
                raise ValueError(f"{invalid_names} must use portable environment-name segments")
            if not _is_https_url(self.bootstrap_provider_endpoint):
                raise ValueError("BOOTSTRAP_PROVIDER_ENDPOINT must be a credential-free HTTPS URL")
            secret_env_name = self.bootstrap_provider_secret_env_name
            if self.environment == "production" and not os.environ.get(secret_env_name):
                raise ValueError(
                    f"Provider bootstrap secret environment variable {secret_env_name} is required"
                )
        return self

    @property
    def resolved_jwks_url(self) -> str:
        return self.auth_jwks_url or f"{self.auth_issuer.rstrip('/')}/protocol/openid-connect/certs"

    @property
    def bootstrap_provider_secret_env_name(self) -> str:
        parts = (
            self.provider_secret_prefix,
            self.bootstrap_provider_secret_namespace,
            self.bootstrap_provider_secret_name,
            self.bootstrap_provider_secret_key,
        )
        return "__".join(part.upper().replace("-", "_") for part in parts)


@lru_cache(maxsize=1)
def get_settings() -> AppSettings:
    return AppSettings()
