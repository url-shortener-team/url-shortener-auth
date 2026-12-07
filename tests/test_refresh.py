from datetime import UTC, datetime, timedelta
from http.cookies import SimpleCookie
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from core.config import AuthSettings
from core.dependencies import get_auth_service, get_auth_settings
from core.exceptions import AuthenticationError
from schemas.auth import SessionTokens
from services.auth import AuthService

HEADERS = {"Origin": "https://app.example.test", "X-CSRF-Protection": "1"}


@pytest.fixture
def fake_service(registration_app: FastAPI) -> SimpleNamespace:
    service = SimpleNamespace(
        refresh=AsyncMock(
            return_value=SessionTokens(
                access_token="new-access-token",
                refresh_token="new-refresh-token",
                expires_in=900,
            )
        )
    )
    registration_app.dependency_overrides[get_auth_service] = lambda: service
    return service


@pytest.mark.parametrize("cookie_name", ["refresh_token", "session_refresh"])
def test_refresh_uses_configured_cookie_and_returns_new_tokens(
    registration_app: FastAPI,
    registration_auth_settings: AuthSettings,
    fake_service: SimpleNamespace,
    cookie_name: str,
) -> None:
    registration_app.dependency_overrides[get_auth_settings] = lambda: (
        registration_auth_settings.model_copy(update={"cookie_name": cookie_name})
    )
    with TestClient(registration_app, base_url="https://auth.example.test") as client:
        client.cookies.set(cookie_name, "old-refresh-token")
        response = client.post("/api/v1/auth/refresh", headers=HEADERS)
    assert response.status_code == 200
    assert response.json() == {
        "access_token": "new-access-token",
        "token_type": "bearer",
        "expires_in": 900,
    }
    assert "new-refresh-token" not in response.text
    cookie = SimpleCookie(response.headers["set-cookie"])[cookie_name]
    assert cookie.value == "new-refresh-token"
    assert cookie["httponly"] and cookie["secure"]
    assert cookie["path"] == "/api/v1/auth" and cookie["samesite"] == "lax"
    assert cookie["max-age"] == "604800"
    assert response.headers["cache-control"] == "no-store"
    fake_service.refresh.assert_awaited_once_with("old-refresh-token")


@pytest.mark.parametrize("csrf", [True, False])
def test_refresh_rejects_missing_cookie_or_csrf_before_service_creation(
    registration_app: FastAPI, csrf: bool
) -> None:
    def forbidden_service() -> None:
        pytest.fail("Invalid requests must not create the service")

    registration_app.dependency_overrides[get_auth_service] = forbidden_service
    with TestClient(registration_app) as client:
        response = client.post("/api/v1/auth/refresh", headers=HEADERS if csrf else {})
    assert response.status_code == (401 if csrf else 403)
    assert "set-cookie" not in response.headers


def test_refresh_failure_preserves_existing_cookie(
    registration_app: FastAPI, fake_service: SimpleNamespace
) -> None:
    fake_service.refresh.side_effect = AuthenticationError
    with TestClient(registration_app) as client:
        client.cookies.set("refresh_token", "old-refresh-token")
        response = client.post("/api/v1/auth/refresh", headers=HEADERS)
        assert client.cookies.get("refresh_token") == "old-refresh-token"
    assert response.status_code == 401
    assert response.json() == {
        "code": "unauthorized",
        "message": "Authentication is required.",
    }
    assert response.headers["www-authenticate"] == "Bearer"
    assert "set-cookie" not in response.headers


def test_openapi_documents_refresh_without_access_token_or_body(
    registration_app: FastAPI,
) -> None:
    operation = registration_app.openapi()["paths"]["/api/v1/auth/refresh"]["post"]
    assert not operation.get("security")
    assert "requestBody" not in operation
    assert set(operation["responses"]) >= {"200", "401", "403", "422", "500"}


@pytest.mark.anyio
@pytest.mark.parametrize("state", ["missing", "expired", "revoked", "expires-at-lock"])
async def test_invalid_refresh_never_revokes_or_creates_tokens(
    monkeypatch: pytest.MonkeyPatch,
    registration_auth_settings: AuthSettings,
    state: str,
) -> None:
    now = datetime.now(UTC)
    clock = [now]
    token = SimpleNamespace(expires_at=now + timedelta(days=1), revoked_at=None)
    if state == "expired":
        token.expires_at = now - timedelta(seconds=1)
    elif state == "revoked":
        token.revoked_at = now

    async def locked_token(_token_hash: str) -> SimpleNamespace | None:
        if state == "expires-at-lock":
            clock[0] = token.expires_at
        return None if state == "missing" else token

    monkeypatch.setattr(
        "services.auth.datetime", SimpleNamespace(now=lambda _: clock[0])
    )
    uow = SimpleNamespace(
        refresh_tokens=SimpleNamespace(
            find_by_hash_for_update=AsyncMock(side_effect=locked_token),
            revoke=AsyncMock(),
            create=AsyncMock(),
        ),
        commit=AsyncMock(),
    )
    manager = SimpleNamespace(create_access_token=AsyncMock())
    with pytest.raises(AuthenticationError):
        await AuthService(uow, manager, registration_auth_settings).refresh("old-token")
    uow.refresh_tokens.revoke.assert_not_awaited()
    uow.refresh_tokens.create.assert_not_awaited()
    manager.create_access_token.assert_not_awaited()
    uow.commit.assert_not_awaited()
