from collections.abc import AsyncIterator
from functools import lru_cache
from typing import Annotated

from fastapi import Depends

from core.config import AuthSettings, DatabaseSettings
from db.session import create_engine, create_session_factory
from db.uow import UnitOfWork


@lru_cache
def get_auth_settings() -> AuthSettings:
    return AuthSettings()


AuthSettingsDep = Annotated[AuthSettings, Depends(get_auth_settings)]


@lru_cache
def get_database_settings() -> DatabaseSettings:
    return DatabaseSettings()


async def get_uow(
    settings: Annotated[DatabaseSettings, Depends(get_database_settings)],
) -> AsyncIterator[UnitOfWork]:
    engine = create_engine(settings)
    try:
        async with UnitOfWork(create_session_factory(engine)) as uow:
            yield uow
    finally:
        await engine.dispose()


UOWDep = Annotated[UnitOfWork, Depends(get_uow, scope="function")]
