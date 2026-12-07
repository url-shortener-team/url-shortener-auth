from http.cookies import SimpleCookie
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from core.config import AuthSettings
from core.dependencies import get_auth_service
from core.exceptions import AuthenticationError
from schemas.auth import CredentialsRequest, SessionTokens
from services.auth import AuthService

HEADERS = {"Origin": "https://app.example.test", "X-CSRF-Protection": "1"}
BODY = {"username": "alice", "password": "example-password-for-login"}


@pytest.fixture
def fake_service(registration_app: FastAPI) -> SimpleNamespace:
    service = SimpleNamespace(
        login=AsyncMock(
            return_value=SessionTokens(
                access_token="access-token",
                refresh_token="refresh-token",
                expires_in=900,
            )
        )
    )
    registration_app.dependency_overrides[get_auth_service] = lambda: service
    return service


def test_login_returns_access_token_and_sets_refresh_cookie(
    registration_app: FastAPI, fake_service: SimpleNamespace
) -> None:
    with TestClient(registration_app, base_url="https://auth.example.test") as client:
        response = client.post("/api/v1/auth/login", headers=HEADERS, json=BODY)
    assert response.status_code == 200
    assert response.json() == {
        "access_token": "access-token",
        "token_type": "bearer",
        "expires_in": 900,
    }
    assert "refresh-token" not in response.text
    cookie = SimpleCookie(response.headers["set-cookie"])["refresh_token"]
    assert cookie["httponly"] and cookie["secure"]
    assert cookie["path"] == "/api/v1/auth" and cookie["samesite"] == "lax"
    assert cookie["max-age"] == "604800"
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["access-control-allow-origin"] == HEADERS["Origin"]
    credentials = fake_service.login.call_args.args[0]
    assert credentials.username == BODY["username"]
    assert credentials.password.get_secret_value() == BODY["password"]


def test_login_failure_preserves_existing_cookie(
    registration_app: FastAPI, fake_service: SimpleNamespace
) -> None:
    fake_service.login.side_effect = AuthenticationError
    with TestClient(registration_app, base_url="https://auth.example.test") as client:
        client.cookies.set("refresh_token", "previous-refresh-token")
        response = client.post("/api/v1/auth/login", headers=HEADERS, json=BODY)
        assert client.cookies.get("refresh_token") == "previous-refresh-token"
    assert response.status_code == 401
    assert response.json() == {
        "code": "unauthorized",
        "message": "Authentication is required.",
    }
    assert response.headers["www-authenticate"] == "Bearer"
    assert "set-cookie" not in response.headers
    assert BODY["password"] not in response.text


@pytest.mark.parametrize("failure", ["csrf", "validation"])
def test_login_rejects_invalid_requests_before_business_method(
    registration_app: FastAPI, fake_service: SimpleNamespace, failure: str
) -> None:
    with TestClient(registration_app) as client:
        response = client.post(
            "/api/v1/auth/login",
            headers={} if failure == "csrf" else HEADERS,
            json=BODY if failure == "csrf" else {**BODY, "password": "short"},
        )
    assert response.status_code == (403 if failure == "csrf" else 422)
    assert "set-cookie" not in response.headers
    fake_service.login.assert_not_awaited()


def test_openapi_documents_login(registration_app: FastAPI) -> None:
    operation = registration_app.openapi()["paths"]["/api/v1/auth/login"]["post"]
    assert set(operation["responses"]) >= {"200", "401", "403", "422", "500"}
    assert operation["responses"]["200"]["content"]["application/json"]["schema"] == {
        "$ref": "#/components/schemas/AuthResponse"
    }


@pytest.mark.anyio
@pytest.mark.parametrize("user", [None, SimpleNamespace(password_hash=None)])
async def test_missing_password_uses_argon2_work_before_rejecting_login(
    monkeypatch: pytest.MonkeyPatch,
    registration_auth_settings: AuthSettings,
    user: SimpleNamespace | None,
) -> None:
    uow = SimpleNamespace(
        users=SimpleNamespace(find_by_username=AsyncMock(return_value=user)),
        refresh_tokens=SimpleNamespace(create=AsyncMock()),
        commit=AsyncMock(),
    )
    manager = SimpleNamespace(create_access_token=AsyncMock())
    hash_password = AsyncMock(return_value="discarded-hash")
    verify_password = AsyncMock()
    monkeypatch.setattr("services.auth.hash_password", hash_password)
    monkeypatch.setattr("services.auth.verify_password", verify_password)
    with pytest.raises(AuthenticationError):
        await AuthService(uow, manager, registration_auth_settings).login(
            CredentialsRequest(**BODY)
        )
    hash_password.assert_awaited_once_with(BODY["password"])
    verify_password.assert_not_awaited()
    uow.refresh_tokens.create.assert_not_awaited()
    manager.create_access_token.assert_not_awaited()
    uow.commit.assert_not_awaited()
