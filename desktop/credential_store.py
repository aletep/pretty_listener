from __future__ import annotations

import hashlib
import importlib
import threading
from typing import Protocol


KEYRING_SERVICE = "Pretty Listener Desktop"


class RefreshTokenStore(Protocol):
    @property
    def persistent(self) -> bool: ...

    @property
    def fallback_reason(self) -> str | None: ...

    def load_refresh_token(self) -> str | None: ...

    def save_refresh_token(self, refresh_token: str) -> None: ...

    def clear(self) -> None: ...


class MemoryCredentialStore:
    """Process-local token storage used when persistence is unavailable."""

    def __init__(self, refresh_token: str | None = None) -> None:
        self._refresh_token = _clean_token(refresh_token)
        self._lock = threading.RLock()

    @property
    def persistent(self) -> bool:
        return False

    @property
    def fallback_reason(self) -> str | None:
        return "session-only credential storage"

    def load_refresh_token(self) -> str | None:
        with self._lock:
            return self._refresh_token

    def save_refresh_token(self, refresh_token: str) -> None:
        token = _clean_token(refresh_token)
        if token is None:
            raise ValueError("The refresh token cannot be empty")
        with self._lock:
            self._refresh_token = token

    def clear(self) -> None:
        with self._lock:
            self._refresh_token = None


class SecureCredentialStore:
    """Keyring-backed refresh-token storage with a safe in-memory fallback.

    No filesystem fallback is provided. If the platform keyring cannot be used,
    the current token remains available only until the process exits.
    """

    def __init__(
        self,
        issuer: str,
        client_id: str,
        *,
        keyring_module: object | None = None,
    ) -> None:
        self._username = _credential_username(issuer, client_id)
        self._session_token: str | None = None
        self._lock = threading.RLock()
        self._keyring = keyring_module
        self._persistent = False
        self._fallback_reason: str | None = None
        self._backend_name: str | None = None
        self._initialize_keyring()

    @property
    def persistent(self) -> bool:
        with self._lock:
            return self._persistent

    @property
    def fallback_reason(self) -> str | None:
        with self._lock:
            return self._fallback_reason

    @property
    def backend_name(self) -> str | None:
        with self._lock:
            return self._backend_name

    def load_refresh_token(self) -> str | None:
        with self._lock:
            if not self._persistent or self._keyring is None:
                return self._session_token
            try:
                raw = self._keyring.get_password(KEYRING_SERVICE, self._username)
            except Exception as exc:
                self._fall_back(exc)
                return self._session_token
            token = _clean_token(raw)
            self._session_token = token
            return token

    def save_refresh_token(self, refresh_token: str) -> None:
        token = _clean_token(refresh_token)
        if token is None:
            raise ValueError("The refresh token cannot be empty")
        with self._lock:
            self._session_token = token
            if not self._persistent or self._keyring is None:
                return
            try:
                self._keyring.set_password(KEYRING_SERVICE, self._username, token)
            except Exception as exc:
                self._fall_back(exc)

    def clear(self) -> None:
        with self._lock:
            self._session_token = None
            if not self._persistent or self._keyring is None:
                return
            try:
                self._keyring.delete_password(KEYRING_SERVICE, self._username)
            except Exception as exc:
                # Missing credentials and a locked/unavailable keyring both leave
                # local logout complete. Future sessions cannot use this object to
                # recover a token after the fallback is activated.
                self._fall_back(exc)

    def _initialize_keyring(self) -> None:
        if self._keyring is None:
            try:
                self._keyring = importlib.import_module("keyring")
            except Exception as exc:
                self._fall_back(exc)
                return
        try:
            backend = self._keyring.get_keyring()
            priority = float(getattr(backend, "priority", 0))
            if priority <= 0:
                raise RuntimeError("no secure keyring backend")
            backend_module = type(backend).__module__
            backend_class = type(backend).__name__
            backend_identity = f"{backend_module}.{backend_class}".casefold()
            if backend_module.startswith("keyring.backends.fail") or any(
                marker in backend_identity
                for marker in ("plaintext", "unencrypted", "nullkeyring")
            ):
                raise RuntimeError("no secure keyring backend")
            self._backend_name = f"{backend_module}.{backend_class}"
            self._persistent = True
            self._fallback_reason = None
        except Exception as exc:
            self._fall_back(exc)

    def _fall_back(self, exc: BaseException) -> None:
        self._persistent = False
        self._backend_name = None
        self._fallback_reason = (
            "secure credential storage unavailable "
            f"({type(exc).__name__}); using session-only storage"
        )


def _credential_username(issuer: str, client_id: str) -> str:
    scope = f"{issuer.strip().rstrip('/')}\n{client_id.strip()}".encode("utf-8")
    digest = hashlib.sha256(scope).hexdigest()
    return f"oidc-refresh-{digest[:32]}"


def _clean_token(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    token = value.strip()
    return token or None


__all__ = [
    "KEYRING_SERVICE",
    "MemoryCredentialStore",
    "RefreshTokenStore",
    "SecureCredentialStore",
]
