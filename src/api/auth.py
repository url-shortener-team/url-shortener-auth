from fastapi import APIRouter, Depends, Request, Response, status
from fastapi.responses import RedirectResponse

from api.cookies import delete_refresh_cookie, set_refresh_cookie
from core.dependencies import (
    AuthServiceDep,
    AuthSettingsDep,
    CurrentUserDep,
    GitHubOAuthDep,
    GitHubProfileDep,
    GitHubSettingsDep,
    RefreshTokenDep,
    require_csrf,
)
from schemas.auth import AuthResponse, CredentialsRequest, UserResponse
from schemas.errors import ErrorResponse

router = APIRouter(
    prefix="/api/v1/auth",
    tags=["Auth"],
    dependencies=[Depends(require_csrf)],
    responses={
        status.HTTP_403_FORBIDDEN: {
            "model": ErrorResponse,
            "description": "CSRF verification failed.",
        }
    },
)


@router.get(
    "/github/login",
    status_code=status.HTTP_302_FOUND,
    response_class=RedirectResponse,
    description="Starts GitHub sign-in using PKCE S256 and a temporary HttpOnly cookie.",
)
async def github_login(
    request: Request, client: GitHubOAuthDep, settings: GitHubSettingsDep
) -> RedirectResponse:
    response = await client.authorize_redirect(request, str(settings.redirect_uri))
    response.headers["Cache-Control"] = "no-store"
    return response


@router.get(
    "/github/callback",
    status_code=status.HTTP_303_SEE_OTHER,
    response_class=RedirectResponse,
    description="Completes GitHub sign-in and redirects to the configured frontend.",
    responses={
        status.HTTP_303_SEE_OTHER: {
            "description": "Frontend redirect after sign-in or a controlled OAuth error."
        }
    },
)
async def github_callback(
    profile: GitHubProfileDep,
    service: AuthServiceDep,
    settings: AuthSettingsDep,
    github_settings: GitHubSettingsDep,
) -> RedirectResponse:
    refresh_token = await service.login_with_github(profile)
    response = RedirectResponse(
        str(github_settings.frontend_redirect_uri),
        status_code=status.HTTP_303_SEE_OTHER,
    )
    set_refresh_cookie(response, refresh_token.get_secret_value(), settings)
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


@router.post(
    "/register",
    status_code=status.HTTP_201_CREATED,
    responses={
        status.HTTP_409_CONFLICT: {
            "model": ErrorResponse,
            "description": "Username is already taken.",
        }
    },
)
async def register(
    credentials: CredentialsRequest,
    response: Response,
    service: AuthServiceDep,
    settings: AuthSettingsDep,
) -> AuthResponse:
    tokens = await service.register(credentials)
    set_refresh_cookie(response, tokens.refresh_token.get_secret_value(), settings)
    return AuthResponse(
        access_token=tokens.access_token.get_secret_value(),
        expires_in=tokens.expires_in,
    )


@router.post(
    "/login",
    responses={
        status.HTTP_401_UNAUTHORIZED: {
            "model": ErrorResponse,
            "description": "Invalid username or password.",
        }
    },
)
async def login(
    credentials: CredentialsRequest,
    response: Response,
    service: AuthServiceDep,
    settings: AuthSettingsDep,
) -> AuthResponse:
    tokens = await service.login(credentials)
    set_refresh_cookie(response, tokens.refresh_token.get_secret_value(), settings)
    return AuthResponse(
        access_token=tokens.access_token.get_secret_value(),
        expires_in=tokens.expires_in,
    )


@router.post(
    "/refresh",
    description="Rotates the HttpOnly refresh cookie configured by AUTH_COOKIE_NAME.",
    responses={
        status.HTTP_401_UNAUTHORIZED: {
            "model": ErrorResponse,
            "description": "A valid, unexpired and unrevoked Refresh Token is required.",
        }
    },
)
async def refresh(
    refresh_token: RefreshTokenDep,
    response: Response,
    service: AuthServiceDep,
    settings: AuthSettingsDep,
) -> AuthResponse:
    tokens = await service.refresh(refresh_token)
    set_refresh_cookie(response, tokens.refresh_token.get_secret_value(), settings)
    return AuthResponse(
        access_token=tokens.access_token.get_secret_value(),
        expires_in=tokens.expires_in,
    )


@router.post(
    "/logout",
    status_code=status.HTTP_204_NO_CONTENT,
    response_class=Response,
    description="Revokes the current Refresh Token and deletes its HttpOnly cookie.",
    responses={
        status.HTTP_401_UNAUTHORIZED: {
            "model": ErrorResponse,
            "description": "A known Refresh Token cookie is required.",
        }
    },
)
async def logout(
    refresh_token: RefreshTokenDep,
    service: AuthServiceDep,
    settings: AuthSettingsDep,
) -> Response:
    await service.logout(refresh_token)
    response = Response(status_code=status.HTTP_204_NO_CONTENT)
    delete_refresh_cookie(response, settings)
    return response


@router.get(
    "/me",
    responses={
        status.HTTP_401_UNAUTHORIZED: {
            "model": ErrorResponse,
            "description": "A valid Access Token and an existing user are required.",
        }
    },
)
async def me(user: CurrentUserDep, response: Response) -> UserResponse:
    response.headers["Cache-Control"] = "no-store"
    return user
