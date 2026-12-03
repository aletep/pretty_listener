from __future__ import annotations

import asyncio
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from pretty_listener_backend.db.base import utc_now
from pretty_listener_backend.db.models import AudioChunk, RealtimeEvent, TranscriptionAttempt
from pretty_listener_backend.domain.schemas import (
    DialogCreate,
    DialogPatch,
    SpeakerCreate,
    SpeakerPatch,
)
from pretty_listener_backend.domain.service import DomainService
from pretty_listener_backend.errors import AppError
from pretty_listener_backend.events.contracts import ChunkQueuedPayload, EventEnvelope
from pretty_listener_backend.events.outbox import add_realtime_event
from pretty_listener_backend.providers import ProviderResult
from pretty_listener_backend.sync.service import SyncService
from pretty_listener_backend.transcription.service import TranscriptionService

from .conftest import headers
from .test_desktop_cloud_postgres import postgres_client
from .test_transcription import create_session, prepare_and_upload, worker

pytestmark = pytest.mark.integration


async def assert_waiting_for_lock(
    factory: async_sessionmaker[AsyncSession], pid: int, task: asyncio.Task[Any]
) -> None:
    """Observe the actual PostgreSQL lock wait, not a scheduling delay."""
    async with asyncio.timeout(5):
        while True:
            if task.done():
                await task
                raise AssertionError("The concurrent mutation completed before the first commit")
            async with factory() as observer:
                wait_type = await observer.scalar(
                    text("SELECT wait_event_type FROM pg_stat_activity WHERE pid = :pid"),
                    {"pid": pid},
                )
            if wait_type == "Lock":
                return
            await asyncio.sleep(0.01)


async def finish_task(task: asyncio.Task[Any]) -> None:
    if not task.done():
        task.cancel()
    await asyncio.gather(task, return_exceptions=True)


@pytest.mark.parametrize("entity_type", ["dialog", "speaker"])
def test_concurrent_direct_updates_reject_stale_version(entity_type: str) -> None:
    with postgres_client() as client:
        owner_id = UUID(client.get("/v1/me", headers=headers(str(uuid4()))).json()["id"])
        settings = client.app.state.settings
        factory = client.app.state.database.session_factory

        async def scenario() -> None:
            async with factory() as setup:
                domain = DomainService(setup, settings, owner_id, "setup")
                entity = (
                    await domain.create_dialog(DialogCreate(title="original", started_at=utc_now()))
                    if entity_type == "dialog"
                    else await domain.create_speaker(SpeakerCreate(display_name="original"))
                )
                entity_id = entity.id
                await setup.commit()

            async def update(session: AsyncSession, value: str) -> None:
                domain = DomainService(session, settings, owner_id, value)
                if entity_type == "dialog":
                    await domain.update_dialog(entity_id, DialogPatch(title=value, base_version=1))
                else:
                    await domain.update_speaker(
                        entity_id, SpeakerPatch(display_name=value, base_version=1)
                    )

            async with factory() as first, factory() as second:
                # Preload the entity too: the mutator must refresh an identity-map
                # entry after waiting for the owner lock.
                other_domain = DomainService(second, settings, owner_id, "preload")
                if entity_type == "dialog":
                    preloaded = await other_domain.get_dialog(entity_id)
                else:
                    preloaded = await other_domain.get_speaker(entity_id)
                assert preloaded.server_version == 1
                pid = await second.scalar(text("SELECT pg_backend_pid()"))
                await update(first, "first")
                contender = asyncio.create_task(update(second, "second"))
                try:
                    await assert_waiting_for_lock(factory, pid, contender)
                    await first.commit()
                    try:
                        await asyncio.wait_for(contender, 5)
                    except AppError as exc:
                        assert exc.code == "SYNC_VERSION_CONFLICT"
                    else:
                        raise AssertionError("The stale update overwrote the committed value")
                finally:
                    await first.rollback()
                    await finish_task(contender)

        client.portal.call(scenario)


@pytest.mark.parametrize("event_kind", ["domain", "realtime"])
def test_cursor_cannot_advance_past_uncommitted_owner_event(event_kind: str) -> None:
    with postgres_client() as client:
        owner_id = UUID(client.get("/v1/me", headers=headers(str(uuid4()))).json()["id"])
        settings = client.app.state.settings
        factory = client.app.state.database.session_factory

        async def write(session: AsyncSession, label: str) -> None:
            if event_kind == "domain":
                await DomainService(session, settings, owner_id, label).create_dialog(
                    DialogCreate(title=label, started_at=utc_now())
                )
            else:
                await add_realtime_event(
                    session,
                    owner_id=owner_id,
                    event_type=label,
                    payload={},
                    correlation_id=label,
                )

        async def scenario() -> None:
            async with factory() as first, factory() as second:
                await write(first, "first")
                pid = await second.scalar(text("SELECT pg_backend_pid()"))

                async def commit_second() -> None:
                    await write(second, "second")
                    await second.commit()

                contender = asyncio.create_task(commit_second())
                try:
                    await assert_waiting_for_lock(factory, pid, contender)
                    async with factory() as observer:
                        sync = SyncService(observer, settings, owner_id, "poll")
                        changes, cursor, _ = await sync.changes(None, 100)
                        assert changes == []
                        assert (
                            list(
                                await observer.scalars(
                                    select(RealtimeEvent).where(RealtimeEvent.owner_id == owner_id)
                                )
                            )
                            == []
                        )
                    await first.commit()
                    await asyncio.wait_for(contender, 5)
                    async with factory() as observer:
                        if event_kind == "domain":
                            changes, _, _ = await SyncService(
                                observer, settings, owner_id, "poll"
                            ).changes(cursor, 100)
                            assert [row.payload["title"] for row in changes] == ["first", "second"]
                        else:
                            events = list(
                                await observer.scalars(
                                    select(RealtimeEvent)
                                    .where(RealtimeEvent.owner_id == owner_id)
                                    .order_by(RealtimeEvent.cursor)
                                )
                            )
                            assert [row.event_type for row in events] == ["first", "second"]
                finally:
                    await first.rollback()
                    await finish_task(contender)

        client.portal.call(scenario)


def test_committed_cancellation_cannot_be_overwritten_by_worker_result() -> None:
    with postgres_client() as client:
        session_id = create_session(client)
        chunk_id, raw_event, _ = prepare_and_upload(client, session_id, 0, b"TEXT:review")
        client.post(f"/v1/transcription/sessions/{session_id}:finish", headers=headers())
        instance = worker(client)
        envelope = EventEnvelope[ChunkQueuedPayload].model_validate(raw_event)
        factory = instance.session_factory

        async def scenario() -> None:
            token = await instance._claim(envelope)
            assert isinstance(token, UUID)
            async with factory() as setup:
                candidates = await instance.router.candidates(
                    setup,
                    chunk_id=UUID(chunk_id),
                    codec="wav",
                    language="en",
                    task_type="transcribe",
                )
            attempt_id = await instance._start_attempt(envelope, token, candidates[0])
            assert attempt_id is not None
            async with factory() as cancellation:
                service = TranscriptionService(
                    cancellation, instance.settings, instance.storage, envelope.owner_id, "cancel"
                )
                await service.cancel(UUID(session_id))
                # Cancellation is deliberately uncommitted while persistence
                # starts; an unlocked worker would read the previous claim.
                result = asyncio.create_task(
                    instance._persist_result(
                        envelope,
                        token,
                        attempt_id,
                        "mock",
                        None,
                        ProviderResult(text="must not be persisted"),
                        1,
                    )
                )
                try:
                    # Locate this worker's blocked connection by the account lock.
                    async with asyncio.timeout(5):
                        while True:
                            async with factory() as observer:
                                blocked = await observer.scalar(
                                    text(
                                        "SELECT count(*) FROM pg_stat_activity "
                                        "WHERE datname = current_database() "
                                        "AND wait_event_type = 'Lock' "
                                        "AND pid <> pg_backend_pid()"
                                    )
                                )
                            if blocked:
                                break
                            assert not result.done()
                            await asyncio.sleep(0.01)
                    await cancellation.commit()
                    outcome = await asyncio.wait_for(result, 5)
                    assert outcome.state == "cancelled"
                    async with factory() as observer:
                        chunk = await observer.get(AudioChunk, UUID(chunk_id))
                        attempt = await observer.get(TranscriptionAttempt, attempt_id)
                        assert chunk.state == "cancelled"
                        assert attempt.state == "cancelled"
                finally:
                    await cancellation.rollback()
                    await finish_task(result)

        client.portal.call(scenario)
        assert (
            client.get(f"/v1/transcription/sessions/{session_id}", headers=headers()).json()[
                "state"
            ]
            == "cancelled"
        )
        assert (
            client.get(
                f"/v1/transcription/sessions/{session_id}/results", headers=headers()
            ).json()["items"]
            == []
        )


def test_admin_cancel_and_client_finish_use_consistent_lock_order() -> None:
    from pretty_listener_backend.admin.service import AdminService
    from pretty_listener_backend.auth.dependencies import AuthPrincipal
    from pretty_listener_backend.usage import UsageService

    with postgres_client() as client:
        session_id = UUID(create_session(client))
        owner_id = UUID(client.get("/v1/me", headers=headers()).json()["id"])
        settings = client.app.state.settings
        factory = client.app.state.database.session_factory
        storage = client.app.state.object_storage

        async def scenario() -> None:
            async with factory() as first, factory() as second:
                await UsageService(first, settings, owner_id).lock_owner()
                pid = await second.scalar(text("SELECT pg_backend_pid()"))
                admin = AdminService(
                    second,
                    settings,
                    AuthPrincipal("admin", frozenset({"platform_admin"}), {}),
                    "admin-cancel",
                )
                contender = asyncio.create_task(admin.cancel_job(session_id, storage))
                try:
                    await assert_waiting_for_lock(factory, pid, contender)
                    # An admin holding the session row while waiting for our
                    # owner lock would deadlock here.
                    await asyncio.wait_for(
                        TranscriptionService(
                            first, settings, storage, owner_id, "client-finish"
                        ).finish(session_id),
                        5,
                    )
                    await first.commit()
                    try:
                        await asyncio.wait_for(contender, 5)
                    except AppError as exc:
                        assert exc.code == "SESSION_ALREADY_TERMINAL"
                    else:
                        raise AssertionError("The completed session was cancelled")
                finally:
                    await first.rollback()
                    await finish_task(contender)

        client.portal.call(scenario)
