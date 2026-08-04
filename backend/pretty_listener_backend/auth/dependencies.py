from __future__ import annotations

from dataclasses import dataclass
from typing import Annotated, cast
from uuid import UUID

from fastapi import Depends, Request
from fastapi.params import Depends as DependsParam
from sqlalchemy import select

from pretty_listener_backend.db.models import UserProfile
from pretty_listener_backend.errors import AppError


@dataclass(frozen=True)
class AuthPrincipal:
    subject: str
    roles: frozenset[str]


@dataclass(frozen=True)
class CurrentUser:
    id: UUID
    subject: str
    roles: frozenset[str]


async def get_principal(request: Request) -> AuthPrincipal:
    subject, roles = await request.app.state.authenticator.authenticate_headers(request.headers)
    return AuthPrincipal(subject=subject, roles=roles)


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
            await session.commit()
            await session.refresh(profile)
        return CurrentUser(id=profile.id, subject=principal.subject, roles=principal.roles)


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
