from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Annotated, cast
from uuid import UUID

from fastapi import Depends, Request
from fastapi.params import Depends as DependsParam
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from pretty_listener_backend.db.models import UserProfile
from pretty_listener_backend.errors import AppError

bearer_scheme = HTTPBearer(auto_error=False)


@dataclass(frozen=True)
class AuthPrincipal:
    subject: str
    roles: frozenset[str]
    claims: Mapping[str, str | bool]


@dataclass(frozen=True)
class CurrentUser:
    id: UUID
    subject: str
    roles: frozenset[str]
    claims: Mapping[str, str | bool]


async def get_principal(
    request: Request,
    _bearer: Annotated[
        HTTPAuthorizationCredentials | None,
        Depends(bearer_scheme),
    ],
) -> AuthPrincipal:
    authentication_error = getattr(request.state, "authentication_error", None)
    if isinstance(authentication_error, AppError):
        raise authentication_error
    identity = getattr(request.state, "authenticated_identity", None)
    if identity is None:
        identity = await request.app.state.authenticator.authenticate_identity_headers(
            request.headers
        )
    return AuthPrincipal(
        subject=identity.subject,
        roles=identity.roles,
        claims=identity.claims,
    )


async def get_current_user(
    request: Request,
    principal: Annotated[AuthPrincipal, Depends(get_principal)],
) -> CurrentUser:
    session_factory = request.app.state.database.session_factory
    async with session_factory() as session:
        profile = await session.scalar(
            select(UserProfile).where(UserProfile.subject == principal.subject)
        )
        if profile is None:
            profile = UserProfile(subject=principal.subject)
            session.add(profile)
            try:
                await session.commit()
                await session.refresh(profile)
            except IntegrityError:
                # Two first requests for the same Keycloak subject may race. The
                # unique subject constraint elects one creator; the waiter reuses
                # that committed profile instead of surfacing a 500 response.
                await session.rollback()
                profile = await session.scalar(
                    select(UserProfile).where(UserProfile.subject == principal.subject)
                )
                if profile is None:
                    raise
        return CurrentUser(
            id=profile.id,
            subject=principal.subject,
            roles=principal.roles,
            claims=principal.claims,
        )


def require_roles(*required_roles: str) -> DependsParam:
    async def dependency(
        principal: Annotated[AuthPrincipal, Depends(get_principal)],
    ) -> AuthPrincipal:
        if not principal.roles.intersection(required_roles):
            raise AppError(
                "INSUFFICIENT_ROLE",
                "The authenticated account does not have the required role",
                status_code=403,
                details={"required_roles": list(required_roles)},
            )
        return principal

    return cast(DependsParam, Depends(dependency))


PrincipalDep = Annotated[AuthPrincipal, Depends(get_principal)]
CurrentUserDep = Annotated[CurrentUser, Depends(get_current_user)]
