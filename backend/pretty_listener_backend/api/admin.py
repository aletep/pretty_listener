from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, Response, status

from pretty_listener_backend.admin.schemas import (
    AdminJobRead,
    AuditEventRead,
    ProviderConfigCreate,
    ProviderConfigPatch,
    ProviderConfigRead,
    ProviderHealthRead,
    ProviderRouteCreate,
    ProviderRoutePatch,
    ProviderRouteRead,
    RetryJobRequest,
    RetryJobResponse,
)
from pretty_listener_backend.admin.service import AdminService
from pretty_listener_backend.api.dependencies import SessionDep, SettingsDep
from pretty_listener_backend.auth.dependencies import (
    AuthPrincipal,
    get_principal,
    require_roles,
)
from pretty_listener_backend.db.models import (
    AuditEvent,
    ProviderConfig,
    ProviderRoute,
    TranscriptionSession,
)
from pretty_listener_backend.errors import AppError
from pretty_listener_backend.events.publisher import publish_outbox_event
from pretty_listener_backend.providers.router import ProviderRegistry


def require_admin_host(request: Request) -> None:
    allowed = {host.lower() for host in request.app.state.settings.admin_allowed_hosts}
    hostname = (request.url.hostname or "").lower()
    if "*" not in allowed and hostname not in allowed:
        raise AppError(
            "ADMIN_HOST_REQUIRED",
            "Administrative endpoints are available only on the admin ingress",
            status_code=403,
        )


router = APIRouter(
    prefix="/v1/admin",
    tags=["admin"],
    dependencies=[Depends(require_admin_host), require_roles("platform_admin")],
)


def service(
    request: Request,
    session: SessionDep,
    settings: SettingsDep,
    principal: AuthPrincipal,
) -> AdminService:
    return AdminService(session, settings, principal, request.state.correlation_id)


@router.get("/providers", response_model=list[ProviderConfigRead])
async def list_providers(
    request: Request,
    session: SessionDep,
    settings: SettingsDep,
    principal: Annotated[AuthPrincipal, Depends(get_principal)],
) -> list[ProviderConfig]:
    return await service(request, session, settings, principal).list_providers()


@router.post("/providers", response_model=ProviderConfigRead, status_code=status.HTTP_201_CREATED)
async def create_provider(
    data: ProviderConfigCreate,
    request: Request,
    session: SessionDep,
    settings: SettingsDep,
    principal: Annotated[AuthPrincipal, Depends(get_principal)],
) -> ProviderConfig:
    return await service(request, session, settings, principal).create_provider(data)


@router.patch("/providers/{provider_id}", response_model=ProviderConfigRead)
async def update_provider(
    provider_id: UUID,
    data: ProviderConfigPatch,
    request: Request,
    session: SessionDep,
    settings: SettingsDep,
    principal: Annotated[AuthPrincipal, Depends(get_principal)],
) -> ProviderConfig:
    return await service(request, session, settings, principal).update_provider(provider_id, data)


@router.delete("/providers/{provider_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_provider(
    provider_id: UUID,
    request: Request,
    session: SessionDep,
    settings: SettingsDep,
    principal: Annotated[AuthPrincipal, Depends(get_principal)],
) -> Response:
    await service(request, session, settings, principal).delete_provider(provider_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/providers/{provider_id}:healthcheck", response_model=ProviderHealthRead)
async def provider_healthcheck(
    provider_id: UUID,
    request: Request,
    session: SessionDep,
    settings: SettingsDep,
    principal: Annotated[AuthPrincipal, Depends(get_principal)],
) -> ProviderHealthRead:
    provider = await service(request, session, settings, principal).get_provider(provider_id)
    adapter = ProviderRegistry(settings).get(provider)
    health = await adapter.healthcheck()
    return ProviderHealthRead(
        provider_id=provider.id,
        provider_name=provider.name,
        healthy=health.healthy,
        latency_ms=health.latency_ms,
        detail=health.detail,
    )


@router.get("/provider-health", response_model=list[ProviderHealthRead])
async def all_provider_health(
    request: Request,
    session: SessionDep,
    settings: SettingsDep,
    principal: Annotated[AuthPrincipal, Depends(get_principal)],
) -> list[ProviderHealthRead]:
    providers = await service(request, session, settings, principal).list_providers()
    registry = ProviderRegistry(settings)
    results: list[ProviderHealthRead] = []
    for provider in providers:
        health = await registry.get(provider).healthcheck()
        results.append(
            ProviderHealthRead(
                provider_id=provider.id,
                provider_name=provider.name,
                healthy=health.healthy,
                latency_ms=health.latency_ms,
                detail=health.detail,
            )
        )
    return results


@router.get("/routes", response_model=list[ProviderRouteRead])
async def list_routes(
    request: Request,
    session: SessionDep,
    settings: SettingsDep,
    principal: Annotated[AuthPrincipal, Depends(get_principal)],
) -> list[ProviderRoute]:
    return await service(request, session, settings, principal).list_routes()


@router.post("/routes", response_model=ProviderRouteRead, status_code=status.HTTP_201_CREATED)
async def create_route(
    data: ProviderRouteCreate,
    request: Request,
    session: SessionDep,
    settings: SettingsDep,
    principal: Annotated[AuthPrincipal, Depends(get_principal)],
) -> ProviderRoute:
    return await service(request, session, settings, principal).create_route(data)


@router.patch("/routes/{route_id}", response_model=ProviderRouteRead)
async def update_route(
    route_id: UUID,
    data: ProviderRoutePatch,
    request: Request,
    session: SessionDep,
    settings: SettingsDep,
    principal: Annotated[AuthPrincipal, Depends(get_principal)],
) -> ProviderRoute:
    return await service(request, session, settings, principal).update_route(route_id, data)


@router.delete("/routes/{route_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_route(
    route_id: UUID,
    request: Request,
    session: SessionDep,
    settings: SettingsDep,
    principal: Annotated[AuthPrincipal, Depends(get_principal)],
) -> Response:
    await service(request, session, settings, principal).delete_route(route_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/jobs", response_model=list[AdminJobRead])
async def list_jobs(
    request: Request,
    session: SessionDep,
    settings: SettingsDep,
    principal: Annotated[AuthPrincipal, Depends(get_principal)],
    state_filter: Annotated[str | None, Query(alias="state")] = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
) -> list[TranscriptionSession]:
    return await service(request, session, settings, principal).list_jobs(state_filter, limit)


@router.post("/jobs/{job_id}:retry", response_model=RetryJobResponse)
async def retry_job(
    job_id: UUID,
    data: RetryJobRequest,
    request: Request,
    session: SessionDep,
    settings: SettingsDep,
    principal: Annotated[AuthPrincipal, Depends(get_principal)],
) -> RetryJobResponse:
    job, queued, reupload_required, outboxes = await service(
        request, session, settings, principal
    ).retry_job(
        job_id,
        request.app.state.object_storage,
        data.chunk_ids,
    )
    await session.commit()
    for outbox in outboxes:
        await publish_outbox_event(session, request.app.state.event_bus, outbox)
    await session.commit()
    return RetryJobResponse(
        job=AdminJobRead.model_validate(job),
        queued_chunk_ids=[chunk.id for chunk in queued],
        reupload_required_chunk_ids=[chunk.id for chunk in reupload_required],
    )


@router.post("/jobs/{job_id}:cancel", response_model=AdminJobRead)
async def cancel_job(
    job_id: UUID,
    request: Request,
    session: SessionDep,
    settings: SettingsDep,
    principal: Annotated[AuthPrincipal, Depends(get_principal)],
) -> TranscriptionSession:
    job, _cleanup_queued = await service(request, session, settings, principal).cancel_job(
        job_id, request.app.state.object_storage
    )
    return job


@router.get("/audit", response_model=list[AuditEventRead])
async def list_audit(
    request: Request,
    session: SessionDep,
    settings: SettingsDep,
    principal: Annotated[AuthPrincipal, Depends(get_principal)],
    limit: Annotated[int, Query(ge=1, le=1000)] = 200,
) -> list[AuditEvent]:
    return await service(request, session, settings, principal).list_audit(limit)
