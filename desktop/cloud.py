from __future__ import annotations

import ipaddress
import json
import math
import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from typing import Any
from urllib.parse import urljoin, urlsplit, urlunsplit

import httpx

from .runtime import is_frozen, resource_path

DEFAULT_CLOUD_API_BASE_URL = "http://127.0.0.1:8000"
DEFAULT_OIDC_ISSUER = "http://localhost:8080/realms/pretty-listener"
DEFAULT_OIDC_CLIENT_ID = "pretty-listener-desktop"
DEFAULT_CLOUD_TIMEOUT_SECONDS = 30.0
DEFAULT_CLOUD_SUMMARY_TIMEOUT_SECONDS = 180.0
MAX_CLOUD_TIMEOUT_SECONDS = 300.0
MAX_CLOUD_SUMMARY_TIMEOUT_SECONDS = 900.0
BUNDLED_CLOUD_CONFIG_FILENAME = "cloud-config.json"
_FROZEN_OVERRIDE_FLAG = "PRETTY_LISTENER_ALLOW_FROZEN_CLOUD_CONFIG_OVERRIDE"
_DEPLOYMENT_ENVIRONMENT_KEYS = (
    "PRETTY_LISTENER_API_BASE_URL",
    "PRETTY_LISTENER_OIDC_ISSUER",
    "PRETTY_LISTENER_OIDC_CLIENT_ID",
)

JsonObject = dict[str, Any]
JsonResponse = JsonObject | list[Any]
AccessTokenProvider = Callable[[], str | None]


class CloudConfigError(ValueError):
    pass


class CloudApiError(RuntimeError):
    def __init__(
        self,
        code: str,
        message: str,
        status_code: int | None = None,
        details: Mapping[str, Any] | None = None,
        retryable: bool = False,
    ) -> None:
        super().__init__(message)
        self.code = str(code or "CLOUD_API_ERROR")
        self.message = str(message or "Cloud request failed")
        self.status_code = status_code
        self.details = dict(details or {})
        self.retryable = bool(retryable)


@dataclass(frozen=True)
class CloudConfig:
    api_base_url: str = DEFAULT_CLOUD_API_BASE_URL
    oidc_issuer: str = DEFAULT_OIDC_ISSUER
    oidc_client_id: str = DEFAULT_OIDC_CLIENT_ID
    timeout_seconds: float = DEFAULT_CLOUD_TIMEOUT_SECONDS
    summary_timeout_seconds: float = DEFAULT_CLOUD_SUMMARY_TIMEOUT_SECONDS
    allow_insecure_http: bool = False

    @classmethod
    def from_environment(cls) -> "CloudConfig":
        bundled = _load_bundled_cloud_config()
        frozen = is_frozen()
        has_deployment_override = any(
            os.environ.get(name, "").strip() for name in _DEPLOYMENT_ENVIRONMENT_KEYS
        )
        allow_frozen_override = _environment_flag(_FROZEN_OVERRIDE_FLAG)
        if frozen and has_deployment_override and not allow_frozen_override:
            raise CloudConfigError(
                "This signed release does not allow cloud endpoint overrides; "
                f"set {_FROZEN_OVERRIDE_FLAG}=1 only for controlled diagnostics"
            )
        return cls(
            api_base_url=os.environ.get(
                "PRETTY_LISTENER_API_BASE_URL",
                (
                    bundled.api_base_url
                    if bundled is not None
                    else DEFAULT_CLOUD_API_BASE_URL
                ),
            ),
            oidc_issuer=os.environ.get(
                "PRETTY_LISTENER_OIDC_ISSUER",
                bundled.oidc_issuer if bundled is not None else DEFAULT_OIDC_ISSUER,
            ),
            oidc_client_id=os.environ.get(
                "PRETTY_LISTENER_OIDC_CLIENT_ID",
                bundled.oidc_client_id if bundled is not None else DEFAULT_OIDC_CLIENT_ID,
            ),
            timeout_seconds=_positive_float(
                os.environ.get("PRETTY_LISTENER_CLOUD_TIMEOUT_SECONDS"),
                DEFAULT_CLOUD_TIMEOUT_SECONDS,
                maximum=MAX_CLOUD_TIMEOUT_SECONDS,
            ),
            summary_timeout_seconds=_positive_float(
                os.environ.get("PRETTY_LISTENER_CLOUD_SUMMARY_TIMEOUT_SECONDS"),
                DEFAULT_CLOUD_SUMMARY_TIMEOUT_SECONDS,
                maximum=MAX_CLOUD_SUMMARY_TIMEOUT_SECONDS,
            ),
            # A frozen build may override public deployment metadata only via
            # the explicit diagnostic switch above, but it may never weaken
            # transport security. This prevents bearer-token exfiltration via
            # an inherited process environment.
            allow_insecure_http=(
                not frozen
                and _environment_flag("PRETTY_LISTENER_ALLOW_INSECURE_CLOUD_HTTP")
            ),
        ).normalized()

    def normalized(self) -> "CloudConfig":
        client_id = self.oidc_client_id.strip()
        if not client_id or len(client_id) > 255:
            raise CloudConfigError("The OIDC client ID is invalid")
        if is_frozen() and self.allow_insecure_http:
            raise CloudConfigError("A frozen release cannot enable insecure cloud HTTP")
        timeout = _positive_float(
            self.timeout_seconds,
            DEFAULT_CLOUD_TIMEOUT_SECONDS,
            maximum=MAX_CLOUD_TIMEOUT_SECONDS,
        )
        summary_timeout = _positive_float(
            self.summary_timeout_seconds,
            DEFAULT_CLOUD_SUMMARY_TIMEOUT_SECONDS,
            maximum=MAX_CLOUD_SUMMARY_TIMEOUT_SECONDS,
        )
        return replace(
            self,
            api_base_url=_validated_service_url(
                self.api_base_url,
                "cloud API",
                allow_insecure_http=self.allow_insecure_http,
            ),
            oidc_issuer=_validated_service_url(
                self.oidc_issuer,
                "OIDC issuer",
                allow_insecure_http=self.allow_insecure_http,
            ),
            oidc_client_id=client_id,
            timeout_seconds=timeout,
            summary_timeout_seconds=summary_timeout,
        )


def _load_bundled_cloud_config() -> CloudConfig | None:
    """Load public deployment endpoints embedded by native release builders.

    Source installs intentionally keep the loopback development defaults. Frozen
    applications fail closed for cloud features when their public deployment
    metadata is absent or malformed; ``MainWindow`` catches ``CloudConfigError``
    and keeps the local-only path available.
    """

    path = resource_path(BUNDLED_CLOUD_CONFIG_FILENAME)
    if not path.is_file():
        if is_frozen():
            raise CloudConfigError(
                "This release has no bundled cloud configuration; "
                "online sign-in and processing are unavailable"
            )
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise CloudConfigError("The bundled cloud configuration is invalid") from exc
    if not isinstance(payload, dict) or payload.get("schema_version") != 1:
        raise CloudConfigError("The bundled cloud configuration schema is unsupported")
    values: dict[str, str] = {}
    for key in ("api_base_url", "oidc_issuer", "oidc_client_id"):
        value = payload.get(key)
        if not isinstance(value, str) or not value.strip():
            raise CloudConfigError(
                f"The bundled cloud configuration has no valid {key}"
            )
        values[key] = value.strip()
    config = CloudConfig(
        api_base_url=values["api_base_url"],
        oidc_issuer=values["oidc_issuer"],
        oidc_client_id=values["oidc_client_id"],
    ).normalized()
    for label, value in (
        ("cloud API", config.api_base_url),
        ("OIDC issuer", config.oidc_issuer),
    ):
        parts = urlsplit(value)
        hostname = (parts.hostname or "").casefold()
        if (
            parts.scheme != "https"
            or _is_loopback_host(hostname)
            or hostname == "invalid"
            or hostname.endswith(".invalid")
        ):
            raise CloudConfigError(
                f"The bundled {label} URL is not a production HTTPS endpoint"
            )
    return config


class CloudApiClient:
    """Small synchronous client used by desktop worker threads.

    Relative API paths are pinned to ``api_base_url``. Presigned upload URLs are
    handled separately and never receive the bearer token.
    """

    def __init__(
        self,
        config: CloudConfig | str,
        access_token: AccessTokenProvider | None = None,
        *,
        refresh_access_token: AccessTokenProvider | None = None,
        client: httpx.Client | None = None,
    ) -> None:
        if isinstance(config, str):
            config = CloudConfig(api_base_url=config)
        self.config = config.normalized()
        self._access_token = access_token
        self._refresh_access_token = refresh_access_token
        self._owns_client = client is None
        self._client = client or httpx.Client(
            timeout=self.config.timeout_seconds,
            follow_redirects=False,
            # HTTPX otherwise honors HTTP_PROXY even for loopback when an
            # installation has no matching NO_PROXY entry.  Local backend
            # development and the OIDC callback flow must never leave the
            # machine through a proxy.  Keep environment proxies enabled for
            # normal remote cloud deployments.
            trust_env=trust_environment_proxy_for_url(self.config.api_base_url),
        )

    def request(
        self,
        method: str,
        path: str,
        json: object | None = None,
        content: bytes | str | None = None,
        headers: Mapping[str, str] | None = None,
        timeout: float | httpx.Timeout | None = None,
    ) -> JsonResponse:
        if json is not None and content is not None:
            raise ValueError("json and content are mutually exclusive")
        url = self._api_url(path)
        request_headers = self._base_headers(headers)
        token = self._provide_token(self._access_token)
        if token:
            request_headers["Authorization"] = f"Bearer {token}"
        response = self._send_api_request(
            method,
            url,
            json=json,
            content=content,
            headers=request_headers,
            timeout=timeout,
        )
        if response.status_code == 401 and self._refresh_access_token is not None:
            # Another worker may already have refreshed the shared auth client.
            # Reuse that token instead of rotating the refresh token again.
            current_token = self._provide_token(self._access_token)
            refreshed_token = (
                current_token
                if current_token and current_token != token
                else self._provide_token(self._refresh_access_token)
            )
            retry_headers = dict(request_headers)
            if refreshed_token:
                retry_headers["Authorization"] = f"Bearer {refreshed_token}"
            else:
                retry_headers.pop("Authorization", None)
            response = self._send_api_request(
                method,
                url,
                json=json,
                content=content,
                headers=retry_headers,
                timeout=timeout,
            )
        self._raise_for_error(response)
        if response.status_code == 204 or not response.content:
            return {}
        try:
            payload = response.json()
        except ValueError as exc:
            raise CloudApiError(
                "INVALID_CLOUD_RESPONSE",
                "The cloud service returned invalid JSON",
                status_code=response.status_code,
                retryable=False,
            ) from exc
        if not isinstance(payload, (dict, list)):
            raise CloudApiError(
                "INVALID_CLOUD_RESPONSE",
                "The cloud service returned an unsupported response",
                status_code=response.status_code,
                retryable=False,
            )
        return payload

    def upload(
        self,
        url: str,
        data: bytes,
        headers: Mapping[str, str] | None = None,
    ) -> None:
        upload_url = _validated_upload_url(
            url,
            allow_insecure_http=self.config.allow_insecure_http,
        )
        request_headers = {
            str(key): str(value)
            for key, value in (headers or {}).items()
            if key.lower() != "authorization"
        }
        try:
            response = self._client.put(
                upload_url,
                content=bytes(data),
                headers=request_headers,
            )
        except httpx.RequestError as exc:
            raise CloudApiError(
                "CLOUD_UPLOAD_NETWORK_ERROR",
                "The audio upload service is unavailable",
                details={"error_class": type(exc).__name__},
                retryable=True,
            ) from exc
        self._raise_for_error(response, default_code="CLOUD_UPLOAD_FAILED")

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def __enter__(self) -> "CloudApiClient":
        return self

    def __exit__(self, *_args: object) -> None:
        self.close()

    def _api_url(self, path: str) -> str:
        raw_path = str(path or "").strip()
        if not raw_path:
            raise ValueError("Cloud API path cannot be empty")
        if raw_path.startswith("//"):
            raise ValueError("Cloud API path cannot change the configured origin")
        base = self.config.api_base_url.rstrip("/") + "/"
        candidate = urljoin(base, raw_path.lstrip("/"))
        base_parts = urlsplit(base)
        candidate_parts = urlsplit(candidate)
        if (
            candidate_parts.scheme != base_parts.scheme
            or candidate_parts.netloc != base_parts.netloc
        ):
            raise ValueError("Cloud API path cannot change the configured origin")
        return candidate

    def _send_api_request(
        self,
        method: str,
        url: str,
        *,
        json: object | None,
        content: bytes | str | None,
        headers: Mapping[str, str],
        timeout: float | httpx.Timeout | None,
    ) -> httpx.Response:
        try:
            request_kwargs: dict[str, Any] = {
                "json": json,
                "content": content,
                "headers": headers,
            }
            if timeout is not None:
                request_kwargs["timeout"] = timeout
            return self._client.request(method.strip().upper(), url, **request_kwargs)
        except httpx.RequestError as exc:
            raise CloudApiError(
                "CLOUD_NETWORK_ERROR",
                "The cloud service is unavailable",
                details={"error_class": type(exc).__name__},
                retryable=True,
            ) from exc

    @staticmethod
    def _provide_token(provider: AccessTokenProvider | None) -> str | None:
        if provider is None:
            return None
        try:
            token = provider()
        except CloudApiError:
            raise
        except Exception as exc:
            raw_code = getattr(exc, "code", None)
            raw_message = getattr(exc, "message", None)
            code = (
                str(raw_code)
                if isinstance(raw_code, str) and raw_code.strip()
                else "AUTHENTICATION_REQUIRED"
            )
            message = (
                str(raw_message)
                if isinstance(raw_message, str) and raw_message.strip()
                else "Cloud authentication is unavailable"
            )
            raise CloudApiError(
                code,
                message,
                status_code=401,
                retryable=bool(getattr(exc, "retryable", False)),
            ) from exc
        if token is None:
            return None
        cleaned = str(token).strip()
        return cleaned or None

    @staticmethod
    def _base_headers(headers: Mapping[str, str] | None) -> dict[str, str]:
        result = {
            "Accept": "application/json",
            "User-Agent": "PrettyListener-Desktop",
        }
        for key, value in (headers or {}).items():
            if key.lower() == "authorization":
                continue
            result[str(key)] = str(value)
        return result

    @staticmethod
    def _raise_for_error(
        response: httpx.Response,
        *,
        default_code: str = "CLOUD_API_ERROR",
    ) -> None:
        if response.status_code < 400:
            return
        code = default_code
        message = f"Cloud request failed with HTTP {response.status_code}"
        details: dict[str, Any] = {}
        try:
            payload = response.json()
        except ValueError:
            payload = None
        if isinstance(payload, dict):
            if isinstance(payload.get("code"), str) and payload["code"].strip():
                code = payload["code"].strip()
            if isinstance(payload.get("message"), str) and payload["message"].strip():
                message = payload["message"].strip()
            if isinstance(payload.get("details"), dict):
                details = dict(payload["details"])
            request_id = payload.get("request_id")
            if isinstance(request_id, str) and request_id:
                details.setdefault("request_id", request_id)
        retryable = _retryable_status(response.status_code, code)
        raise CloudApiError(
            code,
            message,
            status_code=response.status_code,
            details=details,
            retryable=retryable,
        )


def _validated_service_url(
    value: str,
    label: str,
    *,
    allow_insecure_http: bool,
) -> str:
    raw = str(value or "").strip().rstrip("/")
    parts = urlsplit(raw)
    if (
        parts.scheme not in {"http", "https"}
        or not parts.hostname
        or parts.username is not None
        or parts.password is not None
        or parts.query
        or parts.fragment
    ):
        raise CloudConfigError(f"The {label} URL is invalid")
    if (
        parts.scheme != "https"
        and not allow_insecure_http
        and not _is_loopback_host(parts.hostname)
    ):
        raise CloudConfigError(f"The {label} URL must use HTTPS")
    return urlunsplit((parts.scheme, parts.netloc, parts.path.rstrip("/"), "", ""))


def _validated_upload_url(value: str, *, allow_insecure_http: bool) -> str:
    raw = str(value or "").strip()
    parts = urlsplit(raw)
    if (
        parts.scheme not in {"http", "https"}
        or not parts.hostname
        or parts.username is not None
        or parts.password is not None
        or parts.fragment
    ):
        raise ValueError("The upload URL is invalid")
    if (
        parts.scheme != "https"
        and not allow_insecure_http
        and not _is_loopback_host(parts.hostname)
    ):
        raise ValueError("The upload URL must use HTTPS")
    return raw


def _is_loopback_host(host: str) -> bool:
    normalized = host.strip().strip("[]").casefold()
    if normalized == "localhost":
        return True
    try:
        return ipaddress.ip_address(normalized).is_loopback
    except ValueError:
        return False


def trust_environment_proxy_for_url(value: str) -> bool:
    """Return whether HTTPX may use environment proxies for a service URL."""

    host = urlsplit(str(value or "")).hostname
    return not (host and _is_loopback_host(host))


def _retryable_status(status_code: int, code: str) -> bool:
    normalized_code = code.strip().upper()
    if "QUOTA" in normalized_code or normalized_code in {
        "ENTITLEMENT_REQUIRED",
        "INSUFFICIENT_TOKENS",
    }:
        return False
    return status_code in {408, 425, 429} or status_code >= 500


def _environment_flag(name: str) -> bool:
    return os.environ.get(name, "").strip().casefold() in {"1", "true", "yes", "on"}


def _positive_float(value: object, default: float, *, maximum: float) -> float:
    try:
        parsed = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default
    return parsed if math.isfinite(parsed) and 0 < parsed <= maximum else default


__all__ = [
    "AccessTokenProvider",
    "CloudApiClient",
    "CloudApiError",
    "CloudConfig",
    "CloudConfigError",
    "DEFAULT_CLOUD_API_BASE_URL",
    "DEFAULT_OIDC_CLIENT_ID",
    "DEFAULT_OIDC_ISSUER",
    "JsonObject",
    "JsonResponse",
]
