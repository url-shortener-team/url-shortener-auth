import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from pydantic import BaseModel, Field
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from core import exceptions
from core.config import Settings
from core.exceptions import (
    ApplicationError,
    AuthenticationError,
    ConflictError,
    CSRFError,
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
            "Internal server error. Please try again later.",
        ),
        (NotFoundError, 404, "not_found", "The requested resource was not found."),
        (
            ConflictError,
            409,
            "conflict",
            "A resource with these details already exists.",
        ),
        (AuthenticationError, 401, "unauthorized", "Authentication is required."),
        (CSRFError, 403, "csrf_failed", "CSRF verification failed."),
        (
            PermissionDeniedError,
            403,
            "forbidden",
            "You do not have permission to perform this operation.",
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
    ("status_code", "code", "message", "headers"),
    [
        (400, "bad_request", "Invalid request.", {}),
        (
            401,
            "unauthorized",
            "Authentication is required.",
            {"WWW-Authenticate": "Bearer"},
        ),
        (
            403,
            "forbidden",
            "You do not have permission to perform this operation.",
            {},
        ),
        (404, "not_found", "The requested resource was not found.", {}),
        (
            405,
            "method_not_allowed",
            "This HTTP method is not supported for this endpoint.",
            {"Allow": "GET"},
        ),
        (409, "conflict", "A resource with these details already exists.", {}),
        (418, "http_error", "The request could not be completed.", {}),
        (
            422,
            "validation_error",
            "Invalid request data. Check the submitted fields.",
            {},
        ),
        (
            429,
            "too_many_requests",
            "Too many requests. Please try again later.",
            {"Retry-After": "30"},
        ),
        (500, "internal_error", "Internal server error. Please try again later.", {}),
        (502, "internal_error", "Internal server error. Please try again later.", {}),
        (
            503,
            "service_unavailable",
            "Service temporarily unavailable. Please try again later.",
            {},
        ),
    ],
)
def test_http_errors_preserve_status_and_headers(
    application: FastAPI,
    status_code: int,
    code: str,
    message: str,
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
    assert response.json() == {"code": code, "message": message}
    assert "private-password" not in response.text
    for name, value in headers.items():
        assert response.headers[name] == value


def test_missing_route_uses_error_response(application: FastAPI) -> None:
    with TestClient(application) as client:
        response = client.get("/does-not-exist")

    assert response.status_code == 404
    assert response.json() == {
        "code": "not_found",
        "message": "The requested resource was not found.",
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
        "message": "Invalid request data. Check the submitted fields.",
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
        "message": "Internal server error. Please try again later.",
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


@pytest.mark.parametrize(
    "error",
    [
        SQLAlchemyError("private-database-details"),
        IntegrityError(
            "INSERT INTO auth.refresh_tokens VALUES (:hash)",
            {"hash": "private-token-hash"},
            RuntimeError("DETAIL: private-token-hash"),
        ),
    ],
)
def test_database_errors_are_handled_without_escaping_to_server_logger(
    application: FastAPI, caplog: pytest.LogCaptureFixture, error: SQLAlchemyError
) -> None:
    @application.get("/database-error")
    async def endpoint() -> None:
        raise error

    with TestClient(application) as client:
        response = client.get("/database-error")
    assert response.status_code == 500
    assert response.json()["code"] == "internal_error"
    assert "private-" not in response.text
    assert "private-" not in caplog.text
    record = next(record for record in caplog.records if record.name == "api.handlers")
    assert type(error).__name__ in record.getMessage()
    assert record.exc_info is None


def test_database_errors_keep_fastapi_diagnostics_in_debug_mode() -> None:
    application = create_app(Settings(_env_file=None, app_debug=True))

    @application.get("/database-error")
    async def endpoint() -> None:
        raise SQLAlchemyError("database-debug-diagnostics")

    with TestClient(application, raise_server_exceptions=False) as client:
        response = client.get("/database-error")
    assert response.status_code == 500
    assert "database-debug-diagnostics" in response.text
