from collections.abc import AsyncIterator
from functools import lru_cache
from secrets import compare_digest
from typing import Annotated

from fastapi import Depends, Header, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from core.config import (
    AuthSettings,
    DatabaseSettings,
    GitHubSettings,
    InternalServiceSettings,
    JWTSettings,
)
from core.exceptions import AuthenticationError, CSRFError
from db.session import create_engine, create_session_factory
from db.uow import UnitOfWork
from schemas.auth import AccessTokenClaims, UserResponse
from services.api_keys import ApiKeyService
from services.auth import AuthService
from services.health import HealthService
from utils.tokens import JWTManager


@lru_cache
def get_auth_settings() -> AuthSettings:
    return AuthSettings()


AuthSettingsDep = Annotated[AuthSettings, Depends(get_auth_settings)]


@lru_cache
def get_github_settings() -> GitHubSettings:
    return GitHubSettings()


GitHubSettingsDep = Annotated[GitHubSettings, Depends(get_github_settings)]


@lru_cache
def get_internal_service_settings() -> InternalServiceSettings:
    return InternalServiceSettings()


InternalServiceSettingsDep = Annotated[
    InternalServiceSettings, Depends(get_internal_service_settings)
]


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


async def get_api_key_service(uow: UOWDep) -> ApiKeyService:
    return ApiKeyService(uow)


ApiKeyServiceDep = Annotated[ApiKeyService, Depends(get_api_key_service)]


async def get_refresh_token(request: Request, settings: AuthSettingsDep) -> str:
    token = request.cookies.get(settings.cookie_name)
    if not token:
        raise AuthenticationError
    return token


RefreshTokenDep = Annotated[str, Depends(get_refresh_token)]


async def get_bearer_token(
    request: Request,
    credentials: Annotated[
        HTTPAuthorizationCredentials | None,
        Depends(HTTPBearer(auto_error=False, bearerFormat="JWT")),
    ],
) -> str:
    if credentials is None or len(request.headers.getlist("authorization")) != 1:
        raise AuthenticationError
    return credentials.credentials


BearerTokenDep = Annotated[str, Depends(get_bearer_token)]


async def get_internal_service_token(
    request: Request,
    credentials: Annotated[
        HTTPAuthorizationCredentials | None,
        Depends(
            HTTPBearer(
                auto_error=False,
                scheme_name="InternalServiceBearer",
                description="Shared internal service token.",
            )
        ),
    ],
) -> str:
    if credentials is None or len(request.headers.getlist("authorization")) != 1:
        raise AuthenticationError
    return credentials.credentials


InternalServiceTokenDep = Annotated[str, Depends(get_internal_service_token)]


async def require_internal_service_token(
    token: InternalServiceTokenDep, settings: InternalServiceSettingsDep
) -> None:
    if not compare_digest(
        token.encode(), settings.service_token.get_secret_value().encode()
    ):
        raise AuthenticationError


async def get_access_token_claims(
    token: BearerTokenDep, jwt_manager: JWTManagerDep
) -> AccessTokenClaims:
    return await jwt_manager.decode_access_token(token)


AccessTokenClaimsDep = Annotated[AccessTokenClaims, Depends(get_access_token_claims)]


async def get_current_user(
    claims: AccessTokenClaimsDep, service: AuthServiceDep
) -> UserResponse:
    return await service.get_current_user(claims.sub)


CurrentUserDep = Annotated[UserResponse, Depends(get_current_user)]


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
