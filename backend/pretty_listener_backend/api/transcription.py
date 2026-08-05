from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Request, status

from pretty_listener_backend.api.dependencies import SessionDep, SettingsDep
from pretty_listener_backend.auth.dependencies import CurrentUserDep
from pretty_listener_backend.db.models import AudioChunk
from pretty_listener_backend.domain.schemas import UtteranceRead
from pretty_listener_backend.events.publisher import publish_outbox_event
from pretty_listener_backend.transcription.schemas import (
    CancelResponse,
    ChunkPrepare,
    ChunkPrepareResponse,
    ChunkRead,
    ChunkUploadComplete,
    SessionCreate,
    SessionRead,
    SessionResults,
)
from pretty_listener_backend.transcription.service import TranscriptionService

router = APIRouter(prefix="/v1/transcription", tags=["transcription"])


def service(
    request: Request,
    session: SessionDep,
    settings: SettingsDep,
    user: CurrentUserDep,
) -> TranscriptionService:
    return TranscriptionService(
        session,
        settings,
        request.app.state.object_storage,
        user.id,
        request.state.correlation_id,
    )


@router.post("/sessions", response_model=SessionRead, status_code=status.HTTP_201_CREATED)
async def create_session(
    data: SessionCreate,
    request: Request,
    session: SessionDep,
    settings: SettingsDep,
    user: CurrentUserDep,
) -> SessionRead:
    transcription = service(request, session, settings, user)
    created = await transcription.create_session(data)
    return await transcription.session_read_async(created)


@router.post(
    "/sessions/{session_id}/chunks:prepare",
    response_model=ChunkPrepareResponse,
    status_code=status.HTTP_201_CREATED,
)
async def prepare_chunk(
    session_id: UUID,
    data: ChunkPrepare,
    request: Request,
    session: SessionDep,
    settings: SettingsDep,
    user: CurrentUserDep,
) -> ChunkPrepareResponse:
    chunk, upload = await service(request, session, settings, user).prepare_chunk(session_id, data)
    return ChunkPrepareResponse(
        chunk=ChunkRead.model_validate(chunk),
        upload_url=upload.url,
        headers=upload.headers,
        expires_in=upload.expires_in,
    )


@router.post(
    "/sessions/{session_id}/chunks/{chunk_id}:complete-upload",
    response_model=ChunkRead,
    status_code=status.HTTP_202_ACCEPTED,
)
async def complete_upload(
    session_id: UUID,
    chunk_id: UUID,
    data: ChunkUploadComplete,
    request: Request,
    session: SessionDep,
    settings: SettingsDep,
    user: CurrentUserDep,
) -> AudioChunk:
    chunk, outbox = await service(request, session, settings, user).complete_upload(
        session_id, chunk_id, data
    )
    await session.commit()
    if outbox is not None:
        await publish_outbox_event(session, request.app.state.event_bus, outbox)
        await session.commit()
    return chunk


@router.post(
    "/sessions/{session_id}/chunks/{chunk_id}:prepare-retry-upload",
    response_model=ChunkPrepareResponse,
)
async def prepare_retry_upload(
    session_id: UUID,
    chunk_id: UUID,
    request: Request,
    session: SessionDep,
    settings: SettingsDep,
    user: CurrentUserDep,
) -> ChunkPrepareResponse:
    chunk, upload = await service(request, session, settings, user).prepare_retry_upload(
        session_id, chunk_id
    )
    return ChunkPrepareResponse(
        chunk=ChunkRead.model_validate(chunk),
        upload_url=upload.url,
        headers=upload.headers,
        expires_in=upload.expires_in,
    )


@router.post("/sessions/{session_id}:finish", response_model=SessionRead)
async def finish_session(
    session_id: UUID,
    request: Request,
    session: SessionDep,
    settings: SettingsDep,
    user: CurrentUserDep,
) -> SessionRead:
    transcription = service(request, session, settings, user)
    finished = await transcription.finish(session_id)
    return await transcription.session_read_async(finished)


@router.post("/sessions/{session_id}:cancel", response_model=CancelResponse)
async def cancel_session(
    session_id: UUID,
    request: Request,
    session: SessionDep,
    settings: SettingsDep,
    user: CurrentUserDep,
) -> CancelResponse:
    transcription = service(request, session, settings, user)
    cancelled, cleanup_queued = await transcription.cancel(session_id)
    return CancelResponse(
        session=await transcription.session_read_async(cancelled),
        deleted_objects=0,
        cleanup_queued=cleanup_queued,
    )


@router.get("/sessions/{session_id}", response_model=SessionRead)
async def get_session(
    session_id: UUID,
    request: Request,
    session: SessionDep,
    settings: SettingsDep,
    user: CurrentUserDep,
) -> SessionRead:
    transcription = service(request, session, settings, user)
    found = await transcription.get_session(session_id)
    return await transcription.session_read_async(found)


@router.get("/sessions/{session_id}/results", response_model=SessionResults)
async def session_results(
    session_id: UUID,
    request: Request,
    session: SessionDep,
    settings: SettingsDep,
    user: CurrentUserDep,
) -> SessionResults:
    items = await service(request, session, settings, user).results(session_id)
    return SessionResults(
        session_id=session_id,
        items=[UtteranceRead.model_validate(item).model_dump(mode="json") for item in items],
    )
