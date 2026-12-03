from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Query, Request, Response, status
from sqlalchemy import select

from pretty_listener_backend.api.dependencies import SessionDep, SettingsDep
from pretty_listener_backend.auth.dependencies import CurrentUserDep
from pretty_listener_backend.db.base import utc_now
from pretty_listener_backend.db.locking import lock_owner
from pretty_listener_backend.db.models import Device, UserProfile
from pretty_listener_backend.domain.schemas import (
    DeviceCreate,
    DeviceRead,
    MeRead,
    UsageRead,
    UserClaimsRead,
    UserProfileRead,
    UserSettingsPatch,
)
from pretty_listener_backend.errors import AppError, not_found
from pretty_listener_backend.events.outbox import add_domain_change
from pretty_listener_backend.ids import new_uuid7
from pretty_listener_backend.usage import UsageService

router = APIRouter(prefix="/v1", tags=["account"])


@router.get("/me", response_model=MeRead)
async def me(
    session: SessionDep,
    settings: SettingsDep,
    user: CurrentUserDep,
) -> MeRead:
    profile = await session.scalar(
        select(UserProfile).where(UserProfile.id == user.id, UserProfile.deleted_at.is_(None))
    )
    if profile is None:
        raise not_found("User profile")
    profile_data = UserProfileRead.model_validate(profile).model_dump()
    usage = await UsageService(session, settings, user.id).read(entitlement=profile.entitlement)
    return MeRead(
        **profile_data,
        claims=UserClaimsRead.model_validate(dict(user.claims)),
        usage=usage,
    )


@router.get("/me/usage", response_model=UsageRead)
async def me_usage(
    session: SessionDep,
    settings: SettingsDep,
    user: CurrentUserDep,
) -> UsageRead:
    return await UsageService(session, settings, user.id).read()


@router.patch("/me/settings", response_model=UserProfileRead)
async def update_me(
    data: UserSettingsPatch,
    request: Request,
    session: SessionDep,
    settings: SettingsDep,
    user: CurrentUserDep,
) -> UserProfile:
    await lock_owner(session, user.id)
    profile = await session.scalar(
        select(UserProfile).where(UserProfile.id == user.id, UserProfile.deleted_at.is_(None))
    )
    if profile is None:
        raise not_found("User profile")
    if profile.server_version != data.base_version:
        raise AppError(
            "SYNC_VERSION_CONFLICT",
            "The profile changed on another device",
            status_code=409,
            details={"current": UserProfileRead.model_validate(profile).model_dump(mode="json")},
        )
    if data.locale is not None:
        profile.locale = data.locale
    if data.timezone is not None:
        profile.timezone = data.timezone
    if data.cloud_settings is not None:
        profile.cloud_settings = data.cloud_settings
    profile.server_version += 1
    profile.updated_at = utc_now()
    await session.flush()
    await add_domain_change(
        session,
        settings,
        owner_id=user.id,
        entity_type="user_profile",
        entity_id=profile.id,
        operation="upsert",
        server_version=profile.server_version,
        payload=UserProfileRead.model_validate(profile).model_dump(mode="json"),
        correlation_id=request.state.correlation_id,
    )
    return profile


@router.post("/devices", response_model=DeviceRead, status_code=status.HTTP_201_CREATED)
async def register_device(
    data: DeviceCreate,
    request: Request,
    session: SessionDep,
    settings: SettingsDep,
    user: CurrentUserDep,
) -> Device:
    await lock_owner(session, user.id)
    device = await session.scalar(
        select(Device).where(
            Device.owner_id == user.id,
            Device.installation_id == data.installation_id,
        )
    )
    now = utc_now()
    operation = "upsert"
    if device is None:
        entity_id = data.id or new_uuid7()
        collision = await session.scalar(select(Device.id).where(Device.id == entity_id))
        if collision is not None:
            raise AppError(
                "ENTITY_ID_UNAVAILABLE",
                "The supplied cloud entity ID is unavailable",
                status_code=409,
            )
        device = Device(
            id=entity_id,
            owner_id=user.id,
            installation_id=data.installation_id,
            name=data.name,
            platform=data.platform,
            app_version=data.app_version,
            last_seen_at=now,
        )
        session.add(device)
    else:
        if data.id is not None and device.id != data.id:
            raise AppError(
                "DEVICE_INSTALLATION_CONFLICT",
                "This installation is already registered with another cloud ID",
                status_code=409,
                details={"device_id": str(device.id)},
            )
        changed = (
            device.name != data.name
            or device.platform != data.platform
            or device.app_version != data.app_version
            or device.revoked_at is not None
        )
        device.name = data.name
        device.platform = data.platform
        device.app_version = data.app_version
        device.last_seen_at = now
        device.revoked_at = None
        device.deleted_at = None
        if changed:
            device.server_version += 1
            device.updated_at = now
        else:
            operation = "touch"
    await session.flush()
    if operation != "touch":
        await add_domain_change(
            session,
            settings,
            owner_id=user.id,
            entity_type="device",
            entity_id=device.id,
            operation="upsert",
            server_version=device.server_version,
            payload=DeviceRead.model_validate(device).model_dump(mode="json"),
            correlation_id=request.state.correlation_id,
        )
    return device


@router.get("/devices", response_model=list[DeviceRead])
async def list_devices(
    session: SessionDep,
    user: CurrentUserDep,
    include_revoked: Annotated[bool, Query()] = False,
) -> list[Device]:
    query = select(Device).where(Device.owner_id == user.id)
    if not include_revoked:
        query = query.where(Device.revoked_at.is_(None), Device.deleted_at.is_(None))
    rows = await session.scalars(query.order_by(Device.last_seen_at.desc(), Device.id))
    return list(rows)


@router.delete("/devices/{device_id}", status_code=status.HTTP_204_NO_CONTENT)
async def revoke_device(
    device_id: UUID,
    request: Request,
    session: SessionDep,
    settings: SettingsDep,
    user: CurrentUserDep,
) -> Response:
    await lock_owner(session, user.id)
    device = await session.scalar(
        select(Device).where(Device.id == device_id, Device.owner_id == user.id)
    )
    if device is None:
        raise not_found("Device")
    if device.revoked_at is None:
        now = utc_now()
        device.revoked_at = now
        device.deleted_at = now
        device.updated_at = now
        device.server_version += 1
        await session.flush()
        await add_domain_change(
            session,
            settings,
            owner_id=user.id,
            entity_type="device",
            entity_id=device.id,
            operation="delete",
            server_version=device.server_version,
            payload={"id": str(device.id), "deleted_at": now.isoformat()},
            correlation_id=request.state.correlation_id,
        )
    return Response(status_code=status.HTTP_204_NO_CONTENT)
