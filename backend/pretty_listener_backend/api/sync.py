from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Query, Request

from pretty_listener_backend.api.dependencies import SessionDep, SettingsDep
from pretty_listener_backend.auth.dependencies import CurrentUserDep
from pretty_listener_backend.sync.schemas import (
    BootstrapManifestRequest,
    BootstrapManifestResponse,
    BootstrapPullResponse,
    BootstrapPushRequest,
    SyncChangesResponse,
    SyncPushRequest,
    SyncPushResponse,
)
from pretty_listener_backend.sync.service import SyncService

router = APIRouter(prefix="/v1/sync", tags=["sync"])


def service(
    request: Request,
    session: SessionDep,
    settings: SettingsDep,
    user: CurrentUserDep,
) -> SyncService:
    return SyncService(session, settings, user.id, request.state.correlation_id)


@router.post("/bootstrap/manifest", response_model=BootstrapManifestResponse)
async def bootstrap_manifest(
    data: BootstrapManifestRequest,
    request: Request,
    session: SessionDep,
    settings: SettingsDep,
    user: CurrentUserDep,
) -> BootstrapManifestResponse:
    return await service(request, session, settings, user).manifest(data.device_id, data.entities)


@router.post("/bootstrap/push", response_model=SyncPushResponse)
async def bootstrap_push(
    data: BootstrapPushRequest,
    request: Request,
    session: SessionDep,
    settings: SettingsDep,
    user: CurrentUserDep,
) -> SyncPushResponse:
    sync = service(request, session, settings, user)
    results = await sync.push(data.device_id, data.operations)
    return SyncPushResponse(
        results=results, cursor=sync.cursor_codec.encode(await sync.latest_cursor_value())
    )


@router.get("/bootstrap/pull", response_model=BootstrapPullResponse)
async def bootstrap_pull(
    request: Request,
    session: SessionDep,
    settings: SettingsDep,
    user: CurrentUserDep,
    page_token: Annotated[str | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 200,
) -> BootstrapPullResponse:
    items, next_token, cursor = await service(request, session, settings, user).bootstrap_page(
        page_token, limit
    )
    return BootstrapPullResponse(items=items, next_page_token=next_token, cursor=cursor)


@router.post("/push", response_model=SyncPushResponse)
async def sync_push(
    data: SyncPushRequest,
    request: Request,
    session: SessionDep,
    settings: SettingsDep,
    user: CurrentUserDep,
) -> SyncPushResponse:
    sync = service(request, session, settings, user)
    results = await sync.push(data.device_id, data.operations)
    return SyncPushResponse(
        results=results, cursor=sync.cursor_codec.encode(await sync.latest_cursor_value())
    )


@router.get("/changes", response_model=SyncChangesResponse)
async def sync_changes(
    request: Request,
    session: SessionDep,
    settings: SettingsDep,
    user: CurrentUserDep,
    cursor: Annotated[str | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 200,
) -> SyncChangesResponse:
    changes, next_cursor, has_more = await service(request, session, settings, user).changes(
        cursor, limit
    )
    return SyncChangesResponse(changes=changes, next_cursor=next_cursor, has_more=has_more)
