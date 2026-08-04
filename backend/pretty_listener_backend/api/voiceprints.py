from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Request, Response, status

from pretty_listener_backend.api.dependencies import SessionDep, SettingsDep
from pretty_listener_backend.auth.dependencies import CurrentUserDep
from pretty_listener_backend.db.models import VoiceprintConsent
from pretty_listener_backend.domain.schemas import (
    VoiceprintConsentCreate,
    VoiceprintConsentRead,
    VoiceprintCreate,
    VoiceprintRead,
)
from pretty_listener_backend.domain.voiceprints import VoiceprintService
from pretty_listener_backend.errors import not_found

router = APIRouter(prefix="/v1", tags=["voiceprints"])


def service(
    request: Request,
    session: SessionDep,
    settings: SettingsDep,
    user: CurrentUserDep,
) -> VoiceprintService:
    return VoiceprintService(session, settings, user.id, request.state.correlation_id)


@router.get("/voiceprint-consent", response_model=VoiceprintConsentRead)
async def get_consent(
    request: Request,
    session: SessionDep,
    settings: SettingsDep,
    user: CurrentUserDep,
) -> VoiceprintConsent:
    consent = await service(request, session, settings, user).active_consent()
    if consent is None:
        raise not_found("Voiceprint consent")
    return consent


@router.post(
    "/voiceprint-consent",
    response_model=VoiceprintConsentRead,
    status_code=status.HTTP_201_CREATED,
)
async def grant_consent(
    data: VoiceprintConsentCreate,
    request: Request,
    session: SessionDep,
    settings: SettingsDep,
    user: CurrentUserDep,
) -> VoiceprintConsent:
    return await service(request, session, settings, user).grant_consent(data)


@router.delete("/voiceprint-consent", status_code=status.HTTP_204_NO_CONTENT)
async def withdraw_consent(
    request: Request,
    session: SessionDep,
    settings: SettingsDep,
    user: CurrentUserDep,
) -> Response:
    await service(request, session, settings, user).withdraw_consent()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/speakers/{speaker_id}/voiceprints",
    response_model=VoiceprintRead,
    status_code=status.HTTP_201_CREATED,
)
async def upload_speaker_voiceprint(
    speaker_id: UUID,
    data: VoiceprintCreate,
    request: Request,
    session: SessionDep,
    settings: SettingsDep,
    user: CurrentUserDep,
) -> VoiceprintRead:
    voiceprints = service(request, session, settings, user)
    voiceprint = await voiceprints.upload_speaker_voiceprint(speaker_id, data)
    return voiceprints.speaker_read(voiceprint)


@router.get("/speakers/{speaker_id}/voiceprints", response_model=list[VoiceprintRead])
async def list_speaker_voiceprints(
    speaker_id: UUID,
    request: Request,
    session: SessionDep,
    settings: SettingsDep,
    user: CurrentUserDep,
) -> list[VoiceprintRead]:
    return await service(request, session, settings, user).list_speaker_voiceprints(speaker_id)


@router.post(
    "/utterances/{utterance_id}/voiceprints",
    response_model=VoiceprintRead,
    status_code=status.HTTP_201_CREATED,
)
async def upload_utterance_voiceprint(
    utterance_id: UUID,
    data: VoiceprintCreate,
    request: Request,
    session: SessionDep,
    settings: SettingsDep,
    user: CurrentUserDep,
) -> VoiceprintRead:
    voiceprints = service(request, session, settings, user)
    voiceprint = await voiceprints.upload_utterance_voiceprint(utterance_id, data)
    return voiceprints.utterance_read(voiceprint)


@router.get("/utterances/{utterance_id}/voiceprints", response_model=list[VoiceprintRead])
async def list_utterance_voiceprints(
    utterance_id: UUID,
    request: Request,
    session: SessionDep,
    settings: SettingsDep,
    user: CurrentUserDep,
) -> list[VoiceprintRead]:
    return await service(request, session, settings, user).list_utterance_voiceprints(utterance_id)
