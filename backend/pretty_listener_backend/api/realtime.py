from __future__ import annotations

import asyncio
from uuid import UUID, uuid4

from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from sqlalchemy import select

from pretty_listener_backend.db.models import RealtimeEvent, UserProfile
from pretty_listener_backend.errors import AppError
from pretty_listener_backend.sync.cursor import CursorCodec

router = APIRouter(tags=["events"])


@router.websocket("/v1/events")
async def events(websocket: WebSocket) -> None:
    origin = websocket.headers.get("origin")
    allowed_origins = set(websocket.app.state.settings.cors_allowed_origins)
    if origin and origin not in allowed_origins:
        await websocket.close(code=4403, reason="ORIGIN_NOT_ALLOWED")
        return
    subprotocols = [
        value.strip()
        for value in websocket.headers.get("sec-websocket-protocol", "").split(",")
        if value.strip()
    ]
    try:
        bearer_protocol = next(
            (protocol for protocol in subprotocols if protocol.startswith("bearer.")), None
        )
        if bearer_protocol is not None:
            subject, _roles = await websocket.app.state.authenticator.authenticate_access_token(
                bearer_protocol.removeprefix("bearer.")
            )
        else:
            subject, _roles = await websocket.app.state.authenticator.authenticate_headers(
                websocket.headers
            )
    except AppError as exc:
        await websocket.close(code=4401, reason=exc.code)
        return

    session_factory = websocket.app.state.database.session_factory
    async with session_factory() as session:
        profile = await session.scalar(select(UserProfile).where(UserProfile.subject == subject))
        if profile is None:
            profile = UserProfile(subject=subject)
            session.add(profile)
            await session.commit()
        owner_id: UUID = profile.id

    settings = websocket.app.state.settings
    cursor_codec = CursorCodec(settings.cursor_signing_key.get_secret_value())
    try:
        position = int(
            cursor_codec.decode(websocket.query_params.get("cursor"), purpose="events")["c"]
        )
    except AppError as exc:
        await websocket.close(code=4400, reason=exc.code)
        return

    accepted_protocol = "pretty-listener" if "pretty-listener" in subprotocols else None
    await websocket.accept(subprotocol=accepted_protocol)
    presence_key = f"pretty-listener:presence:{owner_id}:{uuid4()}"
    redis = websocket.app.state.redis
    if redis is not None:
        try:
            await redis.set(presence_key, "connected", ex=60)
        except Exception:
            redis = None
    try:
        while True:
            async with session_factory() as session:
                rows = list(
                    await session.scalars(
                        select(RealtimeEvent)
                        .where(
                            RealtimeEvent.owner_id == owner_id,
                            RealtimeEvent.cursor > position,
                        )
                        .order_by(RealtimeEvent.cursor)
                        .limit(100)
                    )
                )
            if rows:
                if redis is not None:
                    try:
                        await redis.expire(presence_key, 60)
                    except Exception:
                        redis = None
                for event in rows:
                    position = event.cursor
                    await websocket.send_json(
                        {
                            "cursor": cursor_codec.encode(position, purpose="events"),
                            "event_id": str(event.id),
                            "event_type": event.event_type,
                            "occurred_at": event.created_at.isoformat(),
                            "correlation_id": event.correlation_id,
                            "payload": event.payload,
                        }
                    )
                continue
            try:
                message = await asyncio.wait_for(
                    websocket.receive_text(), timeout=settings.websocket_poll_seconds
                )
                if message == "ping":
                    await websocket.send_json({"event_type": "pong"})
            except TimeoutError:
                continue
    except (WebSocketDisconnect, RuntimeError):
        return
    finally:
        if redis is not None:
            try:
                await redis.delete(presence_key)
            except Exception:
                pass
