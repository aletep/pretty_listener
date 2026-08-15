from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Header, Query, Request, Response, status

from pretty_listener_backend.api.dependencies import SessionDep, SettingsDep
from pretty_listener_backend.auth.dependencies import CurrentUserDep
from pretty_listener_backend.db.models import Dialog, DialogSummary, Speaker, Utterance
from pretty_listener_backend.domain.schemas import (
    DialogCreate,
    DialogPatch,
    DialogRead,
    SearchResults,
    SpeakerCreate,
    SpeakerMerge,
    SpeakerPatch,
    SpeakerRead,
    SummaryCreate,
    SummaryJobCreate,
    SummaryRead,
    UtteranceCreate,
    UtteranceRead,
)
from pretty_listener_backend.domain.service import DomainService
from pretty_listener_backend.summary import SummaryJobService

router = APIRouter(prefix="/v1", tags=["domain"])


def service(
    request: Request,
    session: SessionDep,
    settings: SettingsDep,
    user: CurrentUserDep,
) -> DomainService:
    return DomainService(session, settings, user.id, request.state.correlation_id)


@router.post("/dialogs", response_model=DialogRead, status_code=status.HTTP_201_CREATED)
async def create_dialog(
    data: DialogCreate,
    request: Request,
    session: SessionDep,
    settings: SettingsDep,
    user: CurrentUserDep,
) -> Dialog:
    return await service(request, session, settings, user).create_dialog(data)


@router.get("/dialogs", response_model=list[DialogRead])
async def list_dialogs(
    request: Request,
    session: SessionDep,
    settings: SettingsDep,
    user: CurrentUserDep,
) -> list[Dialog]:
    return await service(request, session, settings, user).list_dialogs()


@router.get("/dialogs/{dialog_id}", response_model=DialogRead)
async def get_dialog(
    dialog_id: UUID,
    request: Request,
    session: SessionDep,
    settings: SettingsDep,
    user: CurrentUserDep,
) -> Dialog:
    return await service(request, session, settings, user).get_dialog(dialog_id)


@router.patch("/dialogs/{dialog_id}", response_model=DialogRead)
async def update_dialog(
    dialog_id: UUID,
    data: DialogPatch,
    request: Request,
    session: SessionDep,
    settings: SettingsDep,
    user: CurrentUserDep,
) -> Dialog:
    return await service(request, session, settings, user).update_dialog(dialog_id, data)


@router.delete("/dialogs/{dialog_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_dialog(
    dialog_id: UUID,
    request: Request,
    session: SessionDep,
    settings: SettingsDep,
    user: CurrentUserDep,
    base_version: Annotated[int | None, Query(ge=1)] = None,
) -> Response:
    await service(request, session, settings, user).delete_dialog(dialog_id, base_version)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/dialogs/{dialog_id}/utterances",
    response_model=UtteranceRead,
    status_code=status.HTTP_201_CREATED,
)
async def create_utterance(
    dialog_id: UUID,
    data: UtteranceCreate,
    request: Request,
    session: SessionDep,
    settings: SettingsDep,
    user: CurrentUserDep,
) -> Utterance:
    return await service(request, session, settings, user).create_utterance(dialog_id, data)


@router.get("/dialogs/{dialog_id}/utterances", response_model=list[UtteranceRead])
async def list_utterances(
    dialog_id: UUID,
    request: Request,
    session: SessionDep,
    settings: SettingsDep,
    user: CurrentUserDep,
) -> list[Utterance]:
    return await service(request, session, settings, user).list_utterances(dialog_id)


@router.get("/dialogs/{dialog_id}/search", response_model=SearchResults)
async def search_dialog(
    dialog_id: UUID,
    request: Request,
    session: SessionDep,
    settings: SettingsDep,
    user: CurrentUserDep,
    q: Annotated[str, Query(min_length=1, max_length=500)],
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> SearchResults:
    items = await service(request, session, settings, user).search_utterances(dialog_id, q, limit)
    return SearchResults(
        items=[UtteranceRead.model_validate(item) for item in items],
        total=len(items),
    )


@router.get("/speakers", response_model=list[SpeakerRead])
async def list_speakers(
    request: Request,
    session: SessionDep,
    settings: SettingsDep,
    user: CurrentUserDep,
) -> list[Speaker]:
    return await service(request, session, settings, user).list_speakers()


@router.post("/speakers", response_model=SpeakerRead, status_code=status.HTTP_201_CREATED)
async def create_speaker(
    data: SpeakerCreate,
    request: Request,
    session: SessionDep,
    settings: SettingsDep,
    user: CurrentUserDep,
) -> Speaker:
    return await service(request, session, settings, user).create_speaker(data)


@router.patch("/speakers/{speaker_id}", response_model=SpeakerRead)
async def rename_speaker(
    speaker_id: UUID,
    data: SpeakerPatch,
    request: Request,
    session: SessionDep,
    settings: SettingsDep,
    user: CurrentUserDep,
) -> Speaker:
    return await service(request, session, settings, user).update_speaker(speaker_id, data)


@router.delete("/speakers/{speaker_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_speaker_label(
    speaker_id: UUID,
    request: Request,
    session: SessionDep,
    settings: SettingsDep,
    user: CurrentUserDep,
) -> Response:
    await service(request, session, settings, user).delete_speaker_label(speaker_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/speakers/merge", response_model=SpeakerRead)
async def merge_speakers(
    data: SpeakerMerge,
    request: Request,
    session: SessionDep,
    settings: SettingsDep,
    user: CurrentUserDep,
) -> Speaker:
    return await service(request, session, settings, user).merge_speakers(
        data.source_ids, data.target_id
    )


@router.get("/dialogs/{dialog_id}/summaries", response_model=list[SummaryRead])
async def list_summaries(
    dialog_id: UUID,
    request: Request,
    session: SessionDep,
    settings: SettingsDep,
    user: CurrentUserDep,
) -> list[DialogSummary]:
    return await service(request, session, settings, user).list_summaries(dialog_id)


@router.post(
    "/dialogs/{dialog_id}/summaries",
    response_model=SummaryRead,
    status_code=status.HTTP_201_CREATED,
)
async def create_summary(
    dialog_id: UUID,
    data: SummaryCreate,
    request: Request,
    session: SessionDep,
    settings: SettingsDep,
    user: CurrentUserDep,
) -> DialogSummary:
    return await service(request, session, settings, user).create_summary(dialog_id, data)


@router.post(
    "/dialogs/{dialog_id}/summary-jobs",
    response_model=SummaryRead,
    status_code=status.HTTP_201_CREATED,
)
async def create_summary_job(
    dialog_id: UUID,
    data: SummaryJobCreate,
    request: Request,
    response: Response,
    session: SessionDep,
    settings: SettingsDep,
    user: CurrentUserDep,
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> DialogSummary:
    summary, replayed = await SummaryJobService(
        session,
        settings,
        request.app.state.summary_provider,
        user.id,
        request.state.correlation_id,
    ).generate(dialog_id, data, idempotency_key=idempotency_key)
    if replayed:
        response.status_code = status.HTTP_200_OK
        response.headers["Idempotent-Replayed"] = "true"
    return summary
