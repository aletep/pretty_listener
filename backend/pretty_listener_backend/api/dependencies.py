from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Annotated, cast

from fastapi import Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from pretty_listener_backend.settings import AppSettings


async def get_session(request: Request) -> AsyncIterator[AsyncSession]:
    async with request.app.state.database.session_factory() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise


def get_app_settings(request: Request) -> AppSettings:
    return cast(AppSettings, request.app.state.settings)


SessionDep = Annotated[AsyncSession, Depends(get_session)]
SettingsDep = Annotated[AppSettings, Depends(get_app_settings)]
