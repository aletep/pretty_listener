from __future__ import annotations

import base64
import hashlib
import queue
import secrets
import threading
import time
import webbrowser
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx
import jwt

from .cloud import CloudConfig, trust_environment_proxy_for_url
from .credential_store import RefreshTokenStore, SecureCredentialStore

OIDC_SCOPES = ("openid", "profile", "email", "offline_access")
SUPPORTED_ID_TOKEN_ALGORITHMS = (
    "RS256",
    "RS384",
    "RS512",
    "ES256",
    "ES384",
    "ES512",
    "PS256",
    "PS384",
    "PS512",
    "EdDSA",
)
ACCESS_TOKEN_REFRESH_LEEWAY_SECONDS = 60.0
JWKS_CACHE_SECONDS = 300.0

BrowserOpener = Callable[[str], bool | None]


class AuthError(RuntimeError):
    def __init__(self, code: str, message: str, *, retryable: bool = False) -> None:
        super().__init__(message)
        self.code = str(code or "AUTH_ERROR")
        self.message = str(message or "Authentication failed")
        self.retryable = bool(retryable)


@dataclass(frozen=True)
class OidcUser:
    subject: str
    name: str
    email: str = ""
    preferred_username: str = ""
    picture: str | None = None


@dataclass(frozen=True)
class OidcTokens:
    access_token: str
    refresh_token: str
    expires_at: float
    token_type: str = "Bearer"
    id_token: str | None = None
    scopes: tuple[str, ...] = ()

    def needs_refresh(
        self,
        now: float | None = None,
        *,
        leeway_seconds: float = ACCESS_TOKEN_REFRESH_LEEWAY_SECONDS,
    ) -> bool:
        current = time.time() if now is None else now
        return self.expires_at <= current + max(0.0, leeway_seconds)


@dataclass(frozen=True)
class AuthSession:
    user: OidcUser | None
    persistent: bool
    storage_warning: str | None = None


@dataclass(frozen=True)
class _OidcDiscovery:
    issuer: str
    authorization_endpoint: str
    token_endpoint: str
    jwks_uri: str
    userinfo_endpoint: str | None
    revocation_endpoint: str | None
    id_token_algorithms: tuple[str, ...]


@dataclass(frozen=True)
class _AuthorizationCallback:
    code: str | None = None
    error: str | None = None
    error_description: str | None = None


class OidcAuthClient:
    """Desktop OIDC Authorization Code + PKCE client.

    ``login`` is synchronous and intended to run in a desktop worker thread. It
    opens the system browser and receives the one-time authorization code on an
    ephemeral listener bound only to ``127.0.0.1``.
    """

    def __init__(
        self,
        config: CloudConfig | None = None,
        credential_store: RefreshTokenStore | None = None,
        *,
        client: httpx.Client | None = None,
        browser_opener: BrowserOpener | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.config = (config or CloudConfig.from_environment()).normalized()
        self.credential_store = credential_store or SecureCredentialStore(
            self.config.oidc_issuer,
            self.config.oidc_client_id,
        )
        self._owns_client = client is None
        self._client = client or httpx.Client(
            timeout=self.config.timeout_seconds,
            follow_redirects=False,
            trust_env=trust_environment_proxy_for_url(self.config.oidc_issuer),
        )
        self._browser_opener = browser_opener or _open_system_browser
        self._clock = clock
        self._operation_lock = threading.RLock()
        self._state_lock = threading.RLock()
        self._active_receiver: _LoopbackReceiver | None = None
        self._closed = False
        self._discovery: _OidcDiscovery | None = None
        self._jwks_payload: dict[str, Any] | None = None
        self._jwks_cached_at = 0.0
        self._tokens: OidcTokens | None = None
        self._user: OidcUser | None = None

    @property
    def session(self) -> AuthSession | None:
        with self._state_lock:
            if self._tokens is None:
                return None
            return self._session_value()

    @property
    def is_authenticated(self) -> bool:
        with self._state_lock:
            return self._tokens is not None

    def login(self, timeout_seconds: float = 180.0) -> AuthSession:
        with self._operation_lock:
            self._ensure_open()
            discovery = self._discover()
            state = secrets.token_urlsafe(32)
            nonce = secrets.token_urlsafe(32)
            code_verifier = _new_code_verifier()
            code_challenge = _pkce_challenge(code_verifier)
            receiver = _LoopbackReceiver(state)
            with self._state_lock:
                self._active_receiver = receiver
            try:
                authorization_url = _authorization_url(
                    discovery.authorization_endpoint,
                    client_id=self.config.oidc_client_id,
                    redirect_uri=receiver.redirect_uri,
                    state=state,
                    nonce=nonce,
                    code_challenge=code_challenge,
                )
                try:
                    opened = self._browser_opener(authorization_url)
                except Exception as exc:
                    raise AuthError(
                        "AUTH_BROWSER_OPEN_FAILED",
                        "Could not open the system browser",
                        retryable=True,
                    ) from exc
                if opened is False:
                    raise AuthError(
                        "AUTH_BROWSER_OPEN_FAILED",
                        "Could not open the system browser",
                        retryable=True,
                    )
                callback = receiver.wait(timeout_seconds)
            finally:
                receiver.close()
                with self._state_lock:
                    if self._active_receiver is receiver:
                        self._active_receiver = None
            if callback.error:
                description = callback.error_description or "Authorization was denied"
                raise AuthError(
                    "AUTHORIZATION_DENIED",
                    description,
                    retryable=False,
                )
            if not callback.code:
                raise AuthError(
                    "AUTH_CALLBACK_INVALID",
                    "The authorization callback did not contain a code",
                )
            payload = self._post_token_form(
                discovery.token_endpoint,
                {
                    "grant_type": "authorization_code",
                    "client_id": self.config.oidc_client_id,
                    "code": callback.code,
                    "redirect_uri": receiver.redirect_uri,
                    "code_verifier": code_verifier,
                },
            )
            tokens, claims = self._tokens_from_payload(
                payload,
                discovery,
                nonce=nonce,
                previous_refresh_token=None,
            )
            user = _user_from_claims(claims)
            userinfo = self._fetch_userinfo(discovery, tokens.access_token)
            if userinfo is not None:
                if user is not None and user.subject != userinfo.subject:
                    raise AuthError(
                        "AUTH_SUBJECT_MISMATCH",
                        "OIDC UserInfo belongs to another subject",
                    )
                user = userinfo
            self.credential_store.save_refresh_token(tokens.refresh_token)
            with self._state_lock:
                self._tokens = tokens
                self._user = user
                return self._session_value()

    def restore(self) -> AuthSession | None:
        with self._operation_lock:
            self._ensure_open()
            refresh_token = self.credential_store.load_refresh_token()
            if not refresh_token:
                return None
            try:
                return self._refresh_with_token(refresh_token)
            except AuthError as exc:
                if exc.code in {"AUTH_INVALID_GRANT", "AUTH_REFRESH_REJECTED"}:
                    self.credential_store.clear()
                    with self._state_lock:
                        self._tokens = None
                        self._user = None
                    return None
                raise

    def access_token(self) -> str | None:
        # Keep the expiry check and refresh in one critical section. Without
        # this, concurrent worker requests could rotate the same refresh token
        # more than once after observing the same expired access token.
        with self._operation_lock:
            self._ensure_open()
            with self._state_lock:
                tokens = self._tokens
            if tokens is None:
                session = self.restore()
                if session is None:
                    return None
                with self._state_lock:
                    tokens = self._tokens
            if tokens is None:
                return None
            if tokens.needs_refresh(self._clock()):
                self.refresh()
                with self._state_lock:
                    tokens = self._tokens
            return tokens.access_token if tokens is not None else None

    def refresh(self) -> AuthSession:
        with self._operation_lock:
            self._ensure_open()
            with self._state_lock:
                refresh_token = (
                    self._tokens.refresh_token if self._tokens is not None else None
                )
            if not refresh_token:
                refresh_token = self.credential_store.load_refresh_token()
            if not refresh_token:
                raise AuthError(
                    "AUTH_REQUIRED",
                    "No refresh token is available",
                    retryable=False,
                )
            try:
                return self._refresh_with_token(refresh_token)
            except AuthError as exc:
                if exc.code in {"AUTH_INVALID_GRANT", "AUTH_REFRESH_REJECTED"}:
                    self.credential_store.clear()
                    with self._state_lock:
                        self._tokens = None
                        self._user = None
                raise

    def refresh_access_token(self) -> str | None:
        """Force one refresh for a rejected API request and return the new token."""
        self.refresh()
        with self._state_lock:
            return self._tokens.access_token if self._tokens is not None else None

    def logout(self, *, strict: bool = False) -> None:
        with self._operation_lock:
            with self._state_lock:
                tokens = self._tokens
                self._tokens = None
                self._user = None
            refresh_token = (
                tokens.refresh_token
                if tokens is not None
                else self.credential_store.load_refresh_token()
            )
            self.credential_store.clear()
            if not refresh_token:
                return
            try:
                discovery = self._discover()
                if not discovery.revocation_endpoint:
                    return
                response = self._client.post(
                    discovery.revocation_endpoint,
                    data={
                        "token": refresh_token,
                        "token_type_hint": "refresh_token",
                        "client_id": self.config.oidc_client_id,
                    },
                    headers={"Accept": "application/json"},
                )
                if response.status_code >= 400:
                    raise AuthError(
                        "AUTH_LOGOUT_REVOKE_FAILED",
                        "The remote session could not be revoked",
                        retryable=response.status_code >= 500,
                    )
            except (httpx.RequestError, AuthError) as exc:
                if strict:
                    if isinstance(exc, AuthError):
                        raise
                    raise AuthError(
                        "AUTH_LOGOUT_REVOKE_FAILED",
                        "The remote session could not be revoked",
                        retryable=True,
                    ) from exc

    def close(self) -> None:
        with self._state_lock:
            if self._closed:
                return
            self._closed = True
            receiver = self._active_receiver
        if receiver is not None:
            receiver.cancel()
        if self._owns_client:
            self._client.close()

    def __enter__(self) -> "OidcAuthClient":
        return self

    def __exit__(self, *_args: object) -> None:
        self.close()

    def _refresh_with_token(self, refresh_token: str) -> AuthSession:
        discovery = self._discover()
        payload = self._post_token_form(
            discovery.token_endpoint,
            {
                "grant_type": "refresh_token",
                "client_id": self.config.oidc_client_id,
                "refresh_token": refresh_token,
            },
        )
        tokens, claims = self._tokens_from_payload(
            payload,
            discovery,
            nonce=None,
            previous_refresh_token=refresh_token,
        )
        # Persist refresh-token rotation before any optional profile request.
        self.credential_store.save_refresh_token(tokens.refresh_token)
        with self._state_lock:
            existing_user = self._user
            self._tokens = tokens
        user = _user_from_claims(claims) or existing_user
        if user is None:
            user = self._fetch_userinfo(discovery, tokens.access_token)
        with self._state_lock:
            self._user = user
            return self._session_value()

    def _discover(self) -> _OidcDiscovery:
        if self._discovery is not None:
            return self._discovery
        issuer = self.config.oidc_issuer.rstrip("/")
        discovery_url = f"{issuer}/.well-known/openid-configuration"
        payload = self._get_json(discovery_url, "AUTH_DISCOVERY_FAILED")
        if payload.get("issuer") != issuer:
            raise AuthError(
                "AUTH_ISSUER_MISMATCH",
                "OIDC discovery returned an unexpected issuer",
            )
        authorization_endpoint = self._discovery_endpoint(
            payload,
            "authorization_endpoint",
        )
        token_endpoint = self._discovery_endpoint(payload, "token_endpoint")
        jwks_uri = self._discovery_endpoint(payload, "jwks_uri")
        userinfo_endpoint = self._optional_discovery_endpoint(
            payload,
            "userinfo_endpoint",
        )
        revocation_endpoint = self._optional_discovery_endpoint(
            payload,
            "revocation_endpoint",
        )
        raw_algorithms = payload.get("id_token_signing_alg_values_supported")
        algorithms = tuple(
            algorithm
            for algorithm in SUPPORTED_ID_TOKEN_ALGORITHMS
            if not isinstance(raw_algorithms, list) or algorithm in raw_algorithms
        )
        if not algorithms:
            raise AuthError(
                "AUTH_ALGORITHM_UNSUPPORTED",
                "The OIDC issuer does not advertise a supported signing algorithm",
            )
        self._discovery = _OidcDiscovery(
            issuer=issuer,
            authorization_endpoint=authorization_endpoint,
            token_endpoint=token_endpoint,
            jwks_uri=jwks_uri,
            userinfo_endpoint=userinfo_endpoint,
            revocation_endpoint=revocation_endpoint,
            id_token_algorithms=algorithms,
        )
        return self._discovery

    def _tokens_from_payload(
        self,
        payload: Mapping[str, Any],
        discovery: _OidcDiscovery,
        *,
        nonce: str | None,
        previous_refresh_token: str | None,
    ) -> tuple[OidcTokens, dict[str, Any] | None]:
        access_token = _required_token(payload.get("access_token"), "access")
        refresh_token = _clean_token(payload.get("refresh_token")) or previous_refresh_token
        if not refresh_token:
            raise AuthError(
                "AUTH_REFRESH_TOKEN_MISSING",
                "The OIDC issuer did not return a refresh token",
            )
        token_type = str(payload.get("token_type") or "Bearer").strip()
        if token_type.casefold() != "bearer":
            raise AuthError(
                "AUTH_TOKEN_TYPE_UNSUPPORTED",
                "The OIDC issuer returned an unsupported token type",
            )
        try:
            expires_in = float(payload.get("expires_in", 300))
        except (TypeError, ValueError) as exc:
            raise AuthError(
                "AUTH_TOKEN_RESPONSE_INVALID",
                "The OIDC token expiry is invalid",
            ) from exc
        if expires_in < 0:
            raise AuthError(
                "AUTH_TOKEN_RESPONSE_INVALID",
                "The OIDC token expiry is invalid",
            )
        raw_id_token = _clean_token(payload.get("id_token"))
        if nonce is not None and raw_id_token is None:
            raise AuthError(
                "AUTH_ID_TOKEN_MISSING",
                "The OIDC issuer did not return an ID token",
            )
        claims = (
            self._validate_id_token(raw_id_token, discovery, nonce=nonce)
            if raw_id_token is not None
            else None
        )
        raw_scope = payload.get("scope")
        scopes = (
            tuple(part for part in raw_scope.split() if part)
            if isinstance(raw_scope, str)
            else OIDC_SCOPES
        )
        return (
            OidcTokens(
                access_token=access_token,
                refresh_token=refresh_token,
                expires_at=self._clock() + expires_in,
                token_type="Bearer",
                id_token=raw_id_token,
                scopes=scopes,
            ),
            claims,
        )

    def _validate_id_token(
        self,
        id_token: str,
        discovery: _OidcDiscovery,
        *,
        nonce: str | None,
    ) -> dict[str, Any]:
        try:
            header = jwt.get_unverified_header(id_token)
        except jwt.PyJWTError as exc:
            raise AuthError("AUTH_ID_TOKEN_INVALID", "The OIDC ID token is invalid") from exc
        algorithm = header.get("alg")
        key_id = header.get("kid")
        if algorithm not in discovery.id_token_algorithms or not isinstance(key_id, str):
            raise AuthError(
                "AUTH_ID_TOKEN_INVALID",
                "The OIDC ID token uses an unsupported signing key",
            )
        key = self._signing_key(discovery, key_id, str(algorithm))
        try:
            claims = jwt.decode(
                id_token,
                key=key,
                algorithms=[str(algorithm)],
                audience=self.config.oidc_client_id,
                issuer=discovery.issuer,
                leeway=30,
                options={"require": ["exp", "iat", "iss", "aud", "sub"]},
            )
        except jwt.PyJWTError as exc:
            raise AuthError("AUTH_ID_TOKEN_INVALID", "The OIDC ID token is invalid") from exc
        if nonce is not None:
            actual_nonce = claims.get("nonce")
            if not isinstance(actual_nonce, str) or not secrets.compare_digest(
                actual_nonce,
                nonce,
            ):
                raise AuthError(
                    "AUTH_NONCE_MISMATCH",
                    "The OIDC ID token nonce is invalid",
                )
        audience = claims.get("aud")
        if isinstance(audience, list) and len(audience) > 1:
            if claims.get("azp") != self.config.oidc_client_id:
                raise AuthError(
                    "AUTH_AUDIENCE_MISMATCH",
                    "The OIDC authorized party is invalid",
                )
        return dict(claims)

    def _signing_key(
        self,
        discovery: _OidcDiscovery,
        key_id: str,
        algorithm: str,
    ) -> Any:
        for force_refresh in (False, True):
            payload = self._jwks(discovery, force=force_refresh)
            raw_keys = payload.get("keys")
            if not isinstance(raw_keys, list):
                break
            for raw_key in raw_keys:
                if not isinstance(raw_key, dict) or raw_key.get("kid") != key_id:
                    continue
                if raw_key.get("alg") not in {None, algorithm}:
                    continue
                try:
                    parsed_key = jwt.PyJWK.from_dict(raw_key, algorithm=algorithm)
                except (jwt.PyJWTError, ValueError, TypeError):
                    continue
                return parsed_key.key
        raise AuthError(
            "AUTH_SIGNING_KEY_NOT_FOUND",
            "The OIDC signing key was not found",
            retryable=True,
        )

    def _jwks(self, discovery: _OidcDiscovery, *, force: bool) -> dict[str, Any]:
        if (
            not force
            and self._jwks_payload is not None
            and self._clock() - self._jwks_cached_at < JWKS_CACHE_SECONDS
        ):
            return self._jwks_payload
        payload = self._get_json(discovery.jwks_uri, "AUTH_JWKS_FAILED")
        self._jwks_payload = payload
        self._jwks_cached_at = self._clock()
        return payload

    def _fetch_userinfo(
        self,
        discovery: _OidcDiscovery,
        access_token: str,
    ) -> OidcUser | None:
        if not discovery.userinfo_endpoint:
            return None
        try:
            response = self._client.get(
                discovery.userinfo_endpoint,
                headers={
                    "Accept": "application/json",
                    "Authorization": f"Bearer {access_token}",
                },
            )
        except httpx.RequestError as exc:
            raise AuthError(
                "AUTH_USERINFO_FAILED",
                "Could not load the authenticated user profile",
                retryable=True,
            ) from exc
        if response.status_code >= 400:
            raise AuthError(
                "AUTH_USERINFO_FAILED",
                "Could not load the authenticated user profile",
                retryable=response.status_code >= 500,
            )
        try:
            payload = response.json()
        except ValueError as exc:
            raise AuthError(
                "AUTH_USERINFO_FAILED",
                "The OIDC user profile is invalid",
            ) from exc
        if not isinstance(payload, dict):
            raise AuthError(
                "AUTH_USERINFO_FAILED",
                "The OIDC user profile is invalid",
            )
        user = _user_from_claims(payload)
        if user is None:
            raise AuthError(
                "AUTH_USERINFO_FAILED",
                "The OIDC user profile has no subject",
            )
        return user

    def _post_token_form(self, url: str, data: Mapping[str, str]) -> dict[str, Any]:
        try:
            response = self._client.post(
                url,
                data=dict(data),
                headers={"Accept": "application/json"},
            )
        except httpx.RequestError as exc:
            raise AuthError(
                "AUTH_NETWORK_ERROR",
                "The authentication service is unavailable",
                retryable=True,
            ) from exc
        try:
            payload = response.json()
        except ValueError:
            payload = None
        if response.status_code >= 400:
            oauth_error = payload.get("error") if isinstance(payload, dict) else None
            if oauth_error == "invalid_grant":
                code = "AUTH_INVALID_GRANT"
            else:
                code = "AUTH_TOKEN_REQUEST_FAILED"
            description = (
                payload.get("error_description")
                if isinstance(payload, dict)
                and isinstance(payload.get("error_description"), str)
                else "The OIDC token request was rejected"
            )
            raise AuthError(
                code,
                str(description)[:500],
                retryable=response.status_code >= 500,
            )
        if not isinstance(payload, dict):
            raise AuthError(
                "AUTH_TOKEN_RESPONSE_INVALID",
                "The OIDC token response is invalid",
            )
        return payload

    def _get_json(self, url: str, error_code: str) -> dict[str, Any]:
        try:
            response = self._client.get(url, headers={"Accept": "application/json"})
        except httpx.RequestError as exc:
            raise AuthError(
                error_code,
                "The authentication service is unavailable",
                retryable=True,
            ) from exc
        if response.status_code >= 400:
            raise AuthError(
                error_code,
                "The authentication service returned an error",
                retryable=response.status_code >= 500,
            )
        try:
            payload = response.json()
        except ValueError as exc:
            raise AuthError(
                error_code,
                "The authentication service returned invalid JSON",
            ) from exc
        if not isinstance(payload, dict):
            raise AuthError(
                error_code,
                "The authentication service returned an invalid response",
            )
        return payload

    def _discovery_endpoint(self, payload: Mapping[str, Any], key: str) -> str:
        endpoint = self._optional_discovery_endpoint(payload, key)
        if endpoint is None:
            raise AuthError(
                "AUTH_DISCOVERY_INVALID",
                f"OIDC discovery is missing {key}",
            )
        return endpoint

    def _optional_discovery_endpoint(
        self,
        payload: Mapping[str, Any],
        key: str,
    ) -> str | None:
        value = payload.get(key)
        if value is None:
            return None
        if not isinstance(value, str) or not _valid_oidc_endpoint(
            value,
            allow_insecure_http=self.config.allow_insecure_http,
        ):
            raise AuthError(
                "AUTH_DISCOVERY_INVALID",
                f"OIDC discovery contains an invalid {key}",
            )
        return value

    def _session_value(self) -> AuthSession:
        return AuthSession(
            user=self._user,
            persistent=self.credential_store.persistent,
            storage_warning=self.credential_store.fallback_reason,
        )

    def _ensure_open(self) -> None:
        with self._state_lock:
            if self._closed:
                raise AuthError("AUTH_CLIENT_CLOSED", "The authentication client is closed")


class _LoopbackReceiver:
    def __init__(self, expected_state: str) -> None:
        self._expected_state = expected_state
        self._queue: queue.Queue[_AuthorizationCallback | AuthError] = queue.Queue(
            maxsize=1
        )
        self._closed = False
        handler = self._handler_type()
        try:
            self._server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        except OSError as exc:
            raise AuthError(
                "AUTH_LOOPBACK_BIND_FAILED",
                "Could not start the local authorization callback",
                retryable=True,
            ) from exc
        self._server.daemon_threads = True
        port = int(self._server.server_address[1])
        self.redirect_uri = f"http://127.0.0.1:{port}/callback"
        self._thread = threading.Thread(
            target=self._server.serve_forever,
            kwargs={"poll_interval": 0.05},
            name="pretty-listener-auth-callback",
            daemon=True,
        )
        self._thread.start()

    def wait(self, timeout_seconds: float) -> _AuthorizationCallback:
        try:
            item = self._queue.get(timeout=max(0.05, float(timeout_seconds)))
        except queue.Empty as exc:
            raise AuthError(
                "AUTH_TIMEOUT",
                "Timed out waiting for browser authorization",
                retryable=True,
            ) from exc
        if isinstance(item, AuthError):
            raise item
        return item

    def cancel(self) -> None:
        self._put(
            AuthError(
                "AUTH_CANCELLED",
                "Authentication was cancelled",
                retryable=True,
            )
        )
        self.close()

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=1.0)

    def _put(self, value: _AuthorizationCallback | AuthError) -> None:
        try:
            self._queue.put_nowait(value)
        except queue.Full:
            pass

    def _handler_type(self) -> type[BaseHTTPRequestHandler]:
        receiver = self

        class CallbackHandler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                parts = urlsplit(self.path)
                if parts.path != "/callback":
                    self._respond(404, "Not found")
                    return
                values = parse_qs(parts.query, keep_blank_values=True)
                state_values = values.get("state", [])
                if (
                    len(state_values) != 1
                    or not secrets.compare_digest(
                        state_values[0],
                        receiver._expected_state,
                    )
                ):
                    self._respond(400, "Invalid authorization state")
                    return
                error_values = values.get("error", [])
                if len(error_values) == 1 and error_values[0]:
                    descriptions = values.get("error_description", [])
                    receiver._put(
                        _AuthorizationCallback(
                            error=error_values[0][:128],
                            error_description=(
                                descriptions[0][:500]
                                if len(descriptions) == 1
                                else None
                            ),
                        )
                    )
                    self._respond(200, "Sign-in was not completed. Return to Pretty Listener.")
                    return
                code_values = values.get("code", [])
                if len(code_values) != 1 or not code_values[0]:
                    self._respond(400, "Invalid authorization callback")
                    return
                receiver._put(_AuthorizationCallback(code=code_values[0]))
                self._respond(200, "Sign-in complete. You can return to Pretty Listener.")

            def log_message(self, _format: str, *_args: object) -> None:
                # The request target contains a one-time authorization code.
                return

            def _respond(self, status: int, message: str) -> None:
                body = (
                    "<!doctype html><html><head><meta charset='utf-8'>"
                    "<title>Pretty Listener</title></head><body>"
                    f"<p>{message}</p></body></html>"
                ).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Pragma", "no-cache")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        return CallbackHandler


def _authorization_url(
    endpoint: str,
    *,
    client_id: str,
    redirect_uri: str,
    state: str,
    nonce: str,
    code_challenge: str,
) -> str:
    separator = "&" if urlsplit(endpoint).query else "?"
    query = urlencode(
        {
            "response_type": "code",
            "client_id": client_id,
            "redirect_uri": redirect_uri,
            "scope": " ".join(OIDC_SCOPES),
            "state": state,
            "nonce": nonce,
            "code_challenge": code_challenge,
            "code_challenge_method": "S256",
        }
    )
    return f"{endpoint}{separator}{query}"


def _new_code_verifier() -> str:
    # token_urlsafe uses only RFC 7636 unreserved characters and stays within
    # the required 43..128 character range.
    return secrets.token_urlsafe(64)


def _pkce_challenge(code_verifier: str) -> str:
    digest = hashlib.sha256(code_verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")


def _open_system_browser(url: str) -> bool:
    return bool(webbrowser.open(url, new=1, autoraise=True))


def _valid_oidc_endpoint(value: str, *, allow_insecure_http: bool) -> bool:
    parts = urlsplit(value)
    if (
        parts.scheme not in {"http", "https"}
        or not parts.hostname
        or parts.username is not None
        or parts.password is not None
        or parts.fragment
    ):
        return False
    if parts.scheme == "https" or allow_insecure_http:
        return True
    return parts.hostname.casefold() == "localhost" or parts.hostname in {
        "127.0.0.1",
        "::1",
    }


def _required_token(value: object, label: str) -> str:
    token = _clean_token(value)
    if token is None:
        raise AuthError(
            "AUTH_TOKEN_RESPONSE_INVALID",
            f"The OIDC token response has no {label} token",
        )
    return token


def _clean_token(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    cleaned = value.strip()
    return cleaned or None


def _user_from_claims(claims: Mapping[str, Any] | None) -> OidcUser | None:
    if claims is None:
        return None
    subject = claims.get("sub")
    if not isinstance(subject, str) or not subject.strip():
        return None
    preferred_username = _claim_text(claims, "preferred_username")
    email = _claim_text(claims, "email")
    name = _claim_text(claims, "name") or preferred_username or email or subject
    picture = _claim_text(claims, "picture") or None
    return OidcUser(
        subject=subject,
        name=name,
        email=email,
        preferred_username=preferred_username,
        picture=picture,
    )


def _claim_text(claims: Mapping[str, Any], name: str) -> str:
    value = claims.get(name)
    return value.strip() if isinstance(value, str) else ""


__all__ = [
    "ACCESS_TOKEN_REFRESH_LEEWAY_SECONDS",
    "AuthError",
    "AuthSession",
    "OIDC_SCOPES",
    "OidcAuthClient",
    "OidcTokens",
    "OidcUser",
]
