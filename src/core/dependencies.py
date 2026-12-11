import logging
from collections.abc import AsyncIterator
from functools import lru_cache
from secrets import compare_digest
from typing import Annotated

from authlib.integrations.base_client import MismatchingStateError, OAuthError
from authlib.integrations.starlette_client import OAuth, StarletteOAuth2App
from fastapi import Depends, Header, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from httpx2 import HTTPStatusError, RequestError

from core.config import (
    AuthSettings,
    DatabaseSettings,
    GitHubSettings,
    InternalServiceSettings,
    JWTSettings,
)
from core.exceptions import AuthenticationError, CSRFError, GitHubError
from db.session import create_engine, create_session_factory
from db.uow import UnitOfWork
from schemas.auth import AccessTokenClaims, UserResponse
from schemas.github import GitHubOAuthError, GitHubProfile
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


def get_github_oauth(settings: GitHubSettingsDep) -> StarletteOAuth2App:
    logging.getLogger("authlib").setLevel(logging.WARNING)
    oauth = OAuth()
    github = oauth.register(
        "github",
        client_cls=StarletteOAuth2App,
        client_id=settings.client_id,
        client_secret=settings.client_secret.get_secret_value(),
        authorize_url="https://github.com/login/oauth/authorize",
        access_token_url="https://github.com/login/oauth/access_token",
        api_base_url="https://api.github.com/",
        userinfo_endpoint="https://api.github.com/user",
        client_kwargs={
            "code_challenge_method": "S256",
            "token_endpoint_auth_method": "client_secret_post",
            "scope": "",
            "grant_type": "authorization_code",
            "timeout": settings.http_timeout_seconds,
            "follow_redirects": False,
            "trust_env": False,
        },
    )
    github.framework.expires_in = settings.state_ttl_seconds
    return github


GitHubOAuthDep = Annotated[StarletteOAuth2App, Depends(get_github_oauth)]


async def get_github_profile(request: Request, client: GitHubOAuthDep) -> GitHubProfile:
    states = request.query_params.getlist("state")
    state = states[0] if len(states) == 1 else ""
    try:
        if not state or not await client.framework.get_state_data(
            request.session, state
        ):
            raise GitHubError(reason=GitHubOAuthError.INVALID_STATE)
        codes = request.query_params.getlist("code")
        errors = request.query_params.getlist("error")
        if not (
            (len(codes) == 1 and bool(codes[0]) and not errors)
            or (len(errors) == 1 and bool(errors[0]) and not codes)
        ):
            raise GitHubError(reason=GitHubOAuthError.AUTHENTICATION_FAILED)
        token = await client.authorize_access_token(request)
        if not isinstance(token.get("access_token"), str) or not token["access_token"]:
            raise GitHubError(reason=GitHubOAuthError.PROVIDER_UNAVAILABLE)
        profile = await client.userinfo(token=token)
        return GitHubProfile.model_validate(profile)
    except MismatchingStateError:
        raise GitHubError(reason=GitHubOAuthError.INVALID_STATE) from None
    except OAuthError as error:
        if error.error == "access_denied":
            reason = GitHubOAuthError.ACCESS_DENIED
        elif error.error in {
            "invalid_client",
            "incorrect_client_credentials",
            "redirect_uri_mismatch",
            "server_error",
            "temporarily_unavailable",
        }:
            reason = GitHubOAuthError.PROVIDER_UNAVAILABLE
        else:
            reason = GitHubOAuthError.AUTHENTICATION_FAILED
        raise GitHubError(reason=reason) from None
    except HTTPStatusError as error:
        reason = (
            GitHubOAuthError.AUTHENTICATION_FAILED
            if error.response.status_code == 401
            else GitHubOAuthError.PROVIDER_UNAVAILABLE
        )
        raise GitHubError(reason=reason) from None
    except RequestError, ValueError, TypeError:
        raise GitHubError(reason=GitHubOAuthError.PROVIDER_UNAVAILABLE) from None
    finally:
        await client.framework.clear_state_data(request.session, state)


GitHubProfileDep = Annotated[GitHubProfile, Depends(get_github_profile)]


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
