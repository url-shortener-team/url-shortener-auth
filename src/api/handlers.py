from collections.abc import Mapping

from fastapi import FastAPI, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException

from core.exceptions import (
    ApplicationError,
    AuthenticationError,
    ConflictError,
    NotFoundError,
    PermissionDeniedError,
)
from schemas.errors import ErrorResponse

_HTTP_ERRORS: dict[int, tuple[str, str]] = {
    status.HTTP_400_BAD_REQUEST: ("bad_request", "Некорректный запрос."),
    status.HTTP_401_UNAUTHORIZED: ("unauthorized", "Необходима авторизация."),
    status.HTTP_403_FORBIDDEN: ("forbidden", "Недостаточно прав для этой операции."),
    status.HTTP_404_NOT_FOUND: ("not_found", "Запрашиваемый ресурс не найден."),
    status.HTTP_405_METHOD_NOT_ALLOWED: (
        "method_not_allowed",
        "Этот HTTP-метод не поддерживается для данного адреса.",
    ),
    status.HTTP_409_CONFLICT: (
        "conflict",
        "Объект с такими данными уже существует.",
    ),
    status.HTTP_422_UNPROCESSABLE_CONTENT: (
        "validation_error",
        "Некорректные данные запроса. Проверьте переданные поля.",
    ),
    status.HTTP_429_TOO_MANY_REQUESTS: (
        "too_many_requests",
        "Слишком много запросов. Попробуйте позже.",
    ),
    status.HTTP_500_INTERNAL_SERVER_ERROR: (
        "internal_error",
        "Внутренняя ошибка сервера. Попробуйте позже.",
    ),
    status.HTTP_503_SERVICE_UNAVAILABLE: (
        "service_unavailable",
        "Сервис временно недоступен. Попробуйте позже.",
    ),
}


def _error_response(
    status_code: int,
    headers: Mapping[str, str] | None = None,
) -> JSONResponse:
    default_error = (
        _HTTP_ERRORS[status.HTTP_500_INTERNAL_SERVER_ERROR]
        if status_code >= status.HTTP_500_INTERNAL_SERVER_ERROR
        else ("http_error", "Не удалось выполнить запрос.")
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


async def http_exception_handler(_request: Request, exc: HTTPException) -> JSONResponse:
    return _error_response(exc.status_code, headers=exc.headers)


async def request_validation_error_handler(
    _request: Request, _exc: RequestValidationError
) -> JSONResponse:
    return _error_response(status.HTTP_422_UNPROCESSABLE_CONTENT)


async def unexpected_error_handler(_request: Request, _exc: Exception) -> JSONResponse:
    return _error_response(status.HTTP_500_INTERNAL_SERVER_ERROR)


def register_exception_handlers(application: FastAPI) -> None:
    application.exception_handler(ApplicationError)(application_error_handler)
    application.exception_handler(NotFoundError)(not_found_error_handler)
    application.exception_handler(ConflictError)(conflict_error_handler)
    application.exception_handler(AuthenticationError)(authentication_error_handler)
    application.exception_handler(PermissionDeniedError)(
        permission_denied_error_handler
    )
    application.exception_handler(HTTPException)(http_exception_handler)
    application.exception_handler(RequestValidationError)(
        request_validation_error_handler
    )
    application.exception_handler(Exception)(unexpected_error_handler)
    application.router.responses.update(
        {
            status.HTTP_422_UNPROCESSABLE_CONTENT: {
                "model": ErrorResponse,
                "description": "Ошибка валидации данных запроса.",
            },
            status.HTTP_500_INTERNAL_SERVER_ERROR: {
                "model": ErrorResponse,
                "description": "Внутренняя ошибка сервера.",
            },
        }
    )
