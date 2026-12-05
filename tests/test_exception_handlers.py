import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from pydantic import BaseModel, Field

from core import exceptions
from core.config import Settings
from core.exceptions import (
    ApplicationError,
    AuthenticationError,
    ConflictError,
    NotFoundError,
    PermissionDeniedError,
)
from main import create_app


class RequestPayload(BaseModel):
    password: str = Field(min_length=12)


@pytest.fixture
def application() -> FastAPI:
    return create_app(Settings(_env_file=None, app_debug=False, app_docs_enabled=True))


def test_every_custom_exception_has_its_own_handler(application: FastAPI) -> None:
    custom_exceptions = {
        value
        for value in vars(exceptions).values()
        if isinstance(value, type)
        and issubclass(value, Exception)
        and value.__module__ == exceptions.__name__
    }
    assert custom_exceptions
    assert custom_exceptions <= application.exception_handlers.keys()
    handlers = {
        application.exception_handlers[exception_type]
        for exception_type in custom_exceptions
    }
    assert len(handlers) == len(custom_exceptions)


@pytest.mark.parametrize(
    ("exception_type", "status_code", "code", "message"),
    [
        (
            ApplicationError,
            500,
            "internal_error",
            "Внутренняя ошибка сервера. Попробуйте позже.",
        ),
        (NotFoundError, 404, "not_found", "Запрашиваемый ресурс не найден."),
        (ConflictError, 409, "conflict", "Объект с такими данными уже существует."),
        (AuthenticationError, 401, "unauthorized", "Необходима авторизация."),
        (
            PermissionDeniedError,
            403,
            "forbidden",
            "Недостаточно прав для этой операции.",
        ),
    ],
)
def test_custom_error_responses(
    application: FastAPI,
    exception_type: type[ApplicationError],
    status_code: int,
    code: str,
    message: str,
) -> None:
    @application.get("/error")
    async def endpoint() -> None:
        raise exception_type("private-token-and-database-details")

    with TestClient(application, raise_server_exceptions=False) as client:
        response = client.get("/error")

    assert response.status_code == status_code
    assert response.json() == {"code": code, "message": message}
    assert "private-token-and-database-details" not in response.text
    if status_code == 401:
        assert response.headers["www-authenticate"] == "Bearer"


@pytest.mark.parametrize(
    ("status_code", "code", "headers"),
    [
        (401, "unauthorized", {"WWW-Authenticate": "Bearer"}),
        (429, "too_many_requests", {"Retry-After": "30"}),
        (418, "http_error", {}),
        (500, "internal_error", {}),
        (502, "internal_error", {}),
    ],
)
def test_http_errors_preserve_status_and_headers(
    application: FastAPI,
    status_code: int,
    code: str,
    headers: dict[str, str],
) -> None:
    @application.get("/error")
    async def endpoint() -> None:
        raise HTTPException(
            status_code=status_code,
            detail={"password": "private-password"},
            headers=headers,
        )

    with TestClient(application) as client:
        response = client.get("/error")

    assert response.status_code == status_code
    assert response.json()["code"] == code
    assert response.json()["message"]
    assert "private-password" not in response.text
    for name, value in headers.items():
        assert response.headers[name] == value


def test_missing_route_uses_error_response(application: FastAPI) -> None:
    with TestClient(application) as client:
        response = client.get("/does-not-exist")

    assert response.status_code == 404
    assert response.json() == {
        "code": "not_found",
        "message": "Запрашиваемый ресурс не найден.",
    }


def test_unsupported_method_preserves_allow_header(application: FastAPI) -> None:
    @application.get("/resource")
    async def endpoint() -> None:
        return None

    with TestClient(application) as client:
        response = client.post("/resource")

    assert response.status_code == 405
    assert response.json()["code"] == "method_not_allowed"
    assert "GET" in response.headers["allow"]


def test_validation_error_does_not_expose_request_data(application: FastAPI) -> None:
    @application.post("/validate")
    async def endpoint(payload: RequestPayload) -> None:
        return None

    with TestClient(application) as client:
        response = client.post("/validate", json={"password": "private"})
        schema = client.get("/openapi.json").json()

    assert response.status_code == 422
    assert response.json() == {
        "code": "validation_error",
        "message": "Некорректные данные запроса. Проверьте переданные поля.",
    }
    assert "private" not in response.text
    assert "input" not in response.json()
    responses = schema["paths"]["/validate"]["post"]["responses"]
    assert responses["422"]["content"]["application/json"]["schema"] == {
        "$ref": "#/components/schemas/ErrorResponse"
    }


def test_unexpected_error_does_not_expose_internal_details(
    application: FastAPI,
) -> None:
    @application.get("/error")
    async def endpoint() -> None:
        raise RuntimeError("database-password=private-password")

    with TestClient(application, raise_server_exceptions=False) as client:
        response = client.get("/error")

    assert response.status_code == 500
    assert response.json() == {
        "code": "internal_error",
        "message": "Внутренняя ошибка сервера. Попробуйте позже.",
    }
    assert "private-password" not in response.text
    assert "Traceback" not in response.text


def test_custom_error_handler_is_used_with_debug_enabled() -> None:
    application = create_app(Settings(_env_file=None, app_debug=True))

    @application.get("/error")
    async def endpoint() -> None:
        raise ApplicationError("private-error-details")

    with TestClient(application) as client:
        response = client.get("/error")

    assert response.status_code == 500
    assert response.json()["code"] == "internal_error"
    assert "private-error-details" not in response.text
