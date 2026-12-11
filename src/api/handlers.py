import logging
from collections.abc import Mapping

from fastapi import FastAPI, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, RedirectResponse
from sqlalchemy.exc import SQLAlchemyError
from starlette.exceptions import HTTPException

from core.dependencies import get_github_settings
from core.exceptions import (
    ApplicationError,
    AuthenticationError,
    ConflictError,
    CSRFError,
    GitHubError,
    NotFoundError,
    PermissionDeniedError,
)
from schemas.errors import ErrorResponse
from schemas.github import GitHubOAuthError

logger = logging.getLogger(__name__)

_HTTP_ERRORS: dict[int, tuple[str, str]] = {
    status.HTTP_400_BAD_REQUEST: ("bad_request", "Invalid request."),
    status.HTTP_401_UNAUTHORIZED: ("unauthorized", "Authentication is required."),
    status.HTTP_403_FORBIDDEN: (
        "forbidden",
        "You do not have permission to perform this operation.",
    ),
    status.HTTP_404_NOT_FOUND: ("not_found", "The requested resource was not found."),
    status.HTTP_405_METHOD_NOT_ALLOWED: (
        "method_not_allowed",
        "This HTTP method is not supported for this endpoint.",
    ),
    status.HTTP_409_CONFLICT: (
        "conflict",
        "A resource with these details already exists.",
    ),
    status.HTTP_422_UNPROCESSABLE_CONTENT: (
        "validation_error",
        "Invalid request data. Check the submitted fields.",
    ),
    status.HTTP_429_TOO_MANY_REQUESTS: (
        "too_many_requests",
        "Too many requests. Please try again later.",
    ),
    status.HTTP_500_INTERNAL_SERVER_ERROR: (
        "internal_error",
        "Internal server error. Please try again later.",
    ),
    status.HTTP_503_SERVICE_UNAVAILABLE: (
        "service_unavailable",
        "Service temporarily unavailable. Please try again later.",
    ),
}


def _error_response(
    status_code: int,
    headers: Mapping[str, str] | None = None,
) -> JSONResponse:
    default_error = (
        _HTTP_ERRORS[status.HTTP_500_INTERNAL_SERVER_ERROR]
        if status_code >= status.HTTP_500_INTERNAL_SERVER_ERROR
        else ("http_error", "The request could not be completed.")
    )
    code, message = _HTTP_ERRORS.get(status_code, default_error)
    error = ErrorResponse(code=code, message=message)
    return JSONResponse(
        status_code=status_code,
        content=error.model_dump(mode="json"),
        headers=headers,
    )


async def application_error_handler(
    _request: Request, _exc: ApplicationError
) -> JSONResponse:
    return _error_response(status.HTTP_500_INTERNAL_SERVER_ERROR)


async def not_found_error_handler(
    _request: Request, _exc: NotFoundError
) -> JSONResponse:
    return _error_response(status.HTTP_404_NOT_FOUND)


async def conflict_error_handler(
    _request: Request, _exc: ConflictError
) -> JSONResponse:
    return _error_response(status.HTTP_409_CONFLICT)


async def authentication_error_handler(
    _request: Request, _exc: AuthenticationError
) -> JSONResponse:
    return _error_response(
        status.HTTP_401_UNAUTHORIZED,
        headers={"WWW-Authenticate": "Bearer"},
    )


async def permission_denied_error_handler(
    _request: Request, _exc: PermissionDeniedError
) -> JSONResponse:
    return _error_response(status.HTTP_403_FORBIDDEN)


async def csrf_error_handler(_request: Request, _exc: CSRFError) -> JSONResponse:
    error = ErrorResponse(code="csrf_failed", message="CSRF verification failed.")
    return JSONResponse(
        status_code=status.HTTP_403_FORBIDDEN, content=error.model_dump()
    )


async def http_exception_handler(_request: Request, exc: HTTPException) -> JSONResponse:
    return _error_response(exc.status_code, headers=exc.headers)


async def github_error_handler(
    request: Request, exc: GitHubError
) -> JSONResponse | RedirectResponse:
    if request.url.path == "/api/v1/auth/github/callback":
        frontend_uri = str(get_github_settings().frontend_redirect_uri)
        return RedirectResponse(
            f"{frontend_uri}?oauth_error={exc.reason.value}",
            status_code=status.HTTP_303_SEE_OTHER,
            headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"},
        )
    errors = {
        GitHubOAuthError.ACCESS_DENIED: (403, "GitHub sign-in was cancelled."),
        GitHubOAuthError.INVALID_STATE: (
            400,
            "Invalid or expired GitHub sign-in session. Please start again.",
        ),
        GitHubOAuthError.AUTHENTICATION_FAILED: (400, "GitHub sign-in failed."),
        GitHubOAuthError.PROVIDER_UNAVAILABLE: (
            503,
            "GitHub is temporarily unavailable. Please try again later.",
        ),
    }
    status_code, message = errors[exc.reason]
    response = ErrorResponse(code=exc.reason.value, message=message)
    return JSONResponse(
        status_code=status_code,
        content=response.model_dump(),
        headers={"Cache-Control": "no-store"},
    )


async def request_validation_error_handler(
    _request: Request, _exc: RequestValidationError
) -> JSONResponse:
    return _error_response(status.HTTP_422_UNPROCESSABLE_CONTENT)


async def unexpected_error_handler(_request: Request, _exc: Exception) -> JSONResponse:
    logger.error("Unhandled application error (%s).", type(_exc).__name__)
    return _error_response(status.HTTP_500_INTERNAL_SERVER_ERROR)


def register_exception_handlers(application: FastAPI) -> None:
    application.exception_handler(ApplicationError)(application_error_handler)
    application.exception_handler(NotFoundError)(not_found_error_handler)
    application.exception_handler(ConflictError)(conflict_error_handler)
    application.exception_handler(AuthenticationError)(authentication_error_handler)
    application.exception_handler(PermissionDeniedError)(
        permission_denied_error_handler
    )
    application.exception_handler(CSRFError)(csrf_error_handler)
    application.exception_handler(GitHubError)(github_error_handler)
    application.exception_handler(HTTPException)(http_exception_handler)
    application.exception_handler(RequestValidationError)(
        request_validation_error_handler
    )
    if not application.debug:
        application.exception_handler(SQLAlchemyError)(unexpected_error_handler)
    application.exception_handler(Exception)(unexpected_error_handler)
    application.router.responses.update(
        {
            status.HTTP_422_UNPROCESSABLE_CONTENT: {
                "model": ErrorResponse,
                "description": "Request data validation error.",
            },
            status.HTTP_500_INTERNAL_SERVER_ERROR: {
                "model": ErrorResponse,
                "description": "Internal server error.",
            },
        }
    )
