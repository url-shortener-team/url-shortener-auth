from http.cookies import SimpleCookie
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from core.config import AuthSettings
from core.dependencies import get_auth_service, get_auth_settings
from core.exceptions import AuthenticationError

HEADERS = {"Origin": "https://app.example.test", "X-CSRF-Protection": "1"}


@pytest.fixture
def fake_service(registration_app: FastAPI) -> SimpleNamespace:
    service = SimpleNamespace(logout=AsyncMock(return_value=None))
    registration_app.dependency_overrides[get_auth_service] = lambda: service
    return service


@pytest.mark.parametrize("cookie_name", ["refresh_token", "session_refresh"])
def test_logout_returns_empty_204_and_deletes_configured_cookie(
    registration_app: FastAPI,
    registration_auth_settings: AuthSettings,
    fake_service: SimpleNamespace,
    cookie_name: str,
) -> None:
    registration_app.dependency_overrides[get_auth_settings] = lambda: (
        registration_auth_settings.model_copy(update={"cookie_name": cookie_name})
    )
    with TestClient(registration_app, base_url="https://auth.example.test") as client:
        client.cookies.set(
            cookie_name,
            "current-refresh-token",
            domain="auth.example.test",
            path="/api/v1/auth",
        )
        response = client.post("/api/v1/auth/logout", headers=HEADERS)
        assert client.cookies.get(cookie_name) is None
    assert response.status_code == 204 and response.content == b""
    assert "content-type" not in response.headers
    assert response.headers["cache-control"] == "no-store"
    cookie = SimpleCookie(response.headers["set-cookie"])[cookie_name]
    assert cookie["max-age"] == "0" and cookie["expires"]
    assert cookie["path"] == "/api/v1/auth" and cookie["samesite"] == "lax"
    assert cookie["httponly"] and cookie["secure"]
    assert not cookie["domain"]
    fake_service.logout.assert_awaited_once_with("current-refresh-token")


@pytest.mark.parametrize("csrf", [True, False])
def test_logout_checks_cookie_and_csrf_before_creating_service(
    registration_app: FastAPI, csrf: bool
) -> None:
    def forbidden_service() -> None:
        pytest.fail("Invalid requests must not create the service")

    registration_app.dependency_overrides[get_auth_service] = forbidden_service
    with TestClient(registration_app) as client:
        if not csrf:
            client.cookies.set("refresh_token", "current-refresh-token")
        response = client.post("/api/v1/auth/logout", headers=HEADERS if csrf else {})
    assert response.status_code == (401 if csrf else 403)
    assert "set-cookie" not in response.headers


@pytest.mark.parametrize(
    ("error", "status"),
    [(AuthenticationError(), 401), (RuntimeError("private-logout-details"), 500)],
)
def test_logout_does_not_delete_cookie_when_service_fails(
    registration_app: FastAPI,
    fake_service: SimpleNamespace,
    error: Exception,
    status: int,
) -> None:
    fake_service.logout.side_effect = error
    with TestClient(registration_app, raise_server_exceptions=False) as client:
        client.cookies.set("refresh_token", "current-refresh-token")
        response = client.post("/api/v1/auth/logout", headers=HEADERS)
        assert client.cookies.get("refresh_token") == "current-refresh-token"
    assert response.status_code == status
    assert "set-cookie" not in response.headers
    assert "private-" not in response.text


def test_openapi_documents_logout_without_response_body_or_access_token(
    registration_app: FastAPI,
) -> None:
    operation = registration_app.openapi()["paths"]["/api/v1/auth/logout"]["post"]
    assert not operation.get("security")
    assert "requestBody" not in operation
    assert set(operation["responses"]) >= {"204", "401", "403", "422", "500"}
    assert "content" not in operation["responses"]["204"]
