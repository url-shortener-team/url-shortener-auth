from collections.abc import AsyncIterator
from functools import lru_cache
from typing import Annotated

from fastapi import Depends, Header, Request

from core.config import AuthSettings, DatabaseSettings, JWTSettings
from core.exceptions import CSRFError
from db.session import create_engine, create_session_factory
from db.uow import UnitOfWork
from services.auth import AuthService
from services.health import HealthService
from utils.tokens import JWTManager


@lru_cache
def get_auth_settings() -> AuthSettings:
    return AuthSettings()


AuthSettingsDep = Annotated[AuthSettings, Depends(get_auth_settings)]


@lru_cache
def get_jwt_settings() -> JWTSettings:
    return JWTSettings()


@lru_cache
def get_jwt_manager() -> JWTManager:
    return JWTManager(get_jwt_settings())


JWTManagerDep = Annotated[JWTManager, Depends(get_jwt_manager)]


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


async def get_auth_service(
    uow: UOWDep, jwt_manager: JWTManagerDep, settings: AuthSettingsDep
) -> AuthService:
    return AuthService(uow, jwt_manager, settings)


AuthServiceDep = Annotated[AuthService, Depends(get_auth_service)]


async def get_health_service(uow: UOWDep) -> HealthService:
    return HealthService(uow)


HealthServiceDep = Annotated[HealthService, Depends(get_health_service)]


async def require_csrf(
    request: Request,
    settings: AuthSettingsDep,
    csrf_header: Annotated[
        str | None,
        Header(
            alias="X-CSRF-Protection",
            description="Required for session-changing requests. Use the value 1.",
        ),
    ] = None,
) -> None:
    if request.method in {"GET", "HEAD", "OPTIONS"}:
        return
    origins = request.headers.getlist("origin")
    csrf_headers = request.headers.getlist("x-csrf-protection")
    if (
        len(origins) != 1
        or origins[0] not in settings.allowed_origins
        or len(csrf_headers) != 1
        or csrf_header != "1"
    ):
        raise CSRFError
