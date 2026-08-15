from __future__ import annotations

import asyncio
import time
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

import httpx
import jwt
from jwt import InvalidTokenError, PyJWK

from pretty_listener_backend.errors import AppError
from pretty_listener_backend.settings import AppSettings

ALLOWED_ROLES = frozenset({"user", "support", "platform_admin"})
SAFE_PROFILE_CLAIMS = frozenset(
    {"name", "email", "preferred_username", "picture", "email_verified"}
)


@dataclass(frozen=True)
class AuthenticatedIdentity:
    subject: str
    roles: frozenset[str]
    claims: dict[str, str | bool]


class Authenticator:
    def __init__(self, settings: AppSettings) -> None:
        self.settings = settings
        self._jwks: dict[str, Any] | None = None
        self._jwks_expires_at = 0.0
        self._jwks_lock = asyncio.Lock()

    async def authenticate_headers(self, headers: Mapping[str, str]) -> tuple[str, frozenset[str]]:
        identity = await self.authenticate_identity_headers(headers)
        return identity.subject, identity.roles

    async def authenticate_identity_headers(
        self, headers: Mapping[str, str]
    ) -> AuthenticatedIdentity:
        if self.settings.auth_mode == "development":
            subject = headers.get("x-dev-user", "").strip()
            if not subject:
                raise AppError(
                    "AUTHENTICATION_REQUIRED",
                    "X-Dev-User is required in development auth mode",
                    status_code=401,
                )
            raw_roles = headers.get("x-dev-roles", "user")
            roles = frozenset(role.strip() for role in raw_roles.split(",") if role.strip())
            claims: dict[str, str | bool] = {
                "preferred_username": headers.get("x-dev-username", subject).strip() or subject,
                "name": headers.get("x-dev-name", subject).strip() or subject,
            }
            email = headers.get("x-dev-email", "").strip()
            if email:
                claims["email"] = email
            return AuthenticatedIdentity(subject, roles & ALLOWED_ROLES, claims)

        authorization = headers.get("authorization", "")
        scheme, _, token = authorization.partition(" ")
        if scheme.lower() != "bearer" or not token:
            raise AppError(
                "AUTHENTICATION_REQUIRED",
                "A bearer access token is required",
                status_code=401,
            )
        return await self.authenticate_identity_access_token(token)

    async def authenticate_access_token(self, token: str) -> tuple[str, frozenset[str]]:
        identity = await self.authenticate_identity_access_token(token)
        return identity.subject, identity.roles

    async def authenticate_identity_access_token(self, token: str) -> AuthenticatedIdentity:
        if self.settings.auth_mode == "development":
            raise AppError(
                "AUTHENTICATION_REQUIRED",
                "Development authentication requires request headers",
                status_code=401,
            )
        jwks = await self._get_jwks()
        claims = self.validate_token(token, jwks)
        subject = str(claims["sub"])
        return AuthenticatedIdentity(
            subject=subject,
            roles=self.extract_roles(claims),
            claims=self.extract_profile_claims(claims),
        )

    def validate_token(self, token: str, jwks: Mapping[str, Any]) -> dict[str, Any]:
        try:
            header = jwt.get_unverified_header(token)
            kid = header.get("kid")
            algorithm = header.get("alg")
            if algorithm != "RS256" or not kid:
                raise InvalidTokenError("Unsupported signing algorithm or missing kid")
            key_data = next(
                key
                for key in jwks.get("keys", [])
                if key.get("kid") == kid and key.get("kty") == "RSA"
            )
            signing_key = PyJWK.from_dict(key_data, algorithm="RS256").key
            claims = jwt.decode(
                token,
                signing_key,
                algorithms=["RS256"],
                audience=self.settings.auth_audience,
                issuer=self.settings.auth_issuer,
                leeway=self.settings.auth_clock_skew_seconds,
                options={"require": ["exp", "iat", "sub", "iss", "aud"]},
            )
        except (InvalidTokenError, KeyError, StopIteration, TypeError, ValueError) as exc:
            raise AppError(
                "INVALID_ACCESS_TOKEN",
                "The access token is invalid or expired",
                status_code=401,
            ) from exc
        return dict(claims)

    def extract_roles(self, claims: Mapping[str, Any]) -> frozenset[str]:
        roles: set[str] = set()
        realm_access = claims.get("realm_access")
        if isinstance(realm_access, Mapping):
            realm_roles = realm_access.get("roles", [])
            if isinstance(realm_roles, list):
                roles.update(str(role) for role in realm_roles)
        resource_access = claims.get("resource_access")
        if isinstance(resource_access, Mapping):
            client = resource_access.get(self.settings.auth_audience)
            if isinstance(client, Mapping):
                client_roles = client.get("roles", [])
                if isinstance(client_roles, list):
                    roles.update(str(role) for role in client_roles)
        return frozenset(roles & ALLOWED_ROLES)

    @staticmethod
    def extract_profile_claims(claims: Mapping[str, Any]) -> dict[str, str | bool]:
        safe: dict[str, str | bool] = {}
        for name in SAFE_PROFILE_CLAIMS:
            value = claims.get(name)
            if isinstance(value, bool) and name == "email_verified":
                safe[name] = value
            elif isinstance(value, str):
                normalized = value.strip()
                if normalized:
                    safe[name] = normalized
        return safe

    async def _get_jwks(self) -> dict[str, Any]:
        now = time.monotonic()
        if self._jwks is not None and now < self._jwks_expires_at:
            return self._jwks
        async with self._jwks_lock:
            now = time.monotonic()
            if self._jwks is not None and now < self._jwks_expires_at:
                return self._jwks
            try:
                async with httpx.AsyncClient(timeout=5.0) as client:
                    response = await client.get(self.settings.resolved_jwks_url)
                    response.raise_for_status()
                    jwks = response.json()
                if not isinstance(jwks, dict) or not isinstance(jwks.get("keys"), list):
                    raise ValueError("Malformed JWKS response")
            except (httpx.HTTPError, ValueError) as exc:
                raise AppError(
                    "IDENTITY_PROVIDER_UNAVAILABLE",
                    "Unable to validate the access token",
                    status_code=503,
                ) from exc
            self._jwks = jwks
            self._jwks_expires_at = now + self.settings.auth_jwks_cache_seconds
            return jwks
