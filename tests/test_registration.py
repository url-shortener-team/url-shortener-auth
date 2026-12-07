from datetime import UTC, datetime, timedelta
from http.cookies import SimpleCookie
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from core.config import AuthSettings
from core.dependencies import get_auth_service
from core.exceptions import ConflictError
from schemas.auth import CredentialsRequest, SessionTokens
from services.auth import AuthService
from utils.tokens import hash_refresh_token

HEADERS = {"Origin": "https://app.example.test", "X-CSRF-Protection": "1"}
BODY = {"username": "Alice", "password": "example-password-for-registration"}


@pytest.fixture
def fake_service(registration_app: FastAPI) -> SimpleNamespace:
    service = SimpleNamespace(
        register=AsyncMock(
            return_value=SessionTokens(
                access_token="access-token",
                refresh_token="refresh-token",
                expires_in=900,
            )
        )
    )
    registration_app.dependency_overrides[get_auth_service] = lambda: service
    return service


def test_registration_http_returns_only_access_token_and_sets_refresh_cookie(
    registration_app: FastAPI, fake_service: SimpleNamespace
) -> None:
    with TestClient(registration_app, base_url="https://auth.example.test") as client:
        response = client.post("/api/v1/auth/register", headers=HEADERS, json=BODY)
    assert response.status_code == 201
    assert response.json() == {
        "access_token": "access-token",
        "token_type": "bearer",
        "expires_in": 900,
    }
    assert "refresh-token" not in response.text
    assert SimpleCookie(response.headers["set-cookie"])["refresh_token"]["httponly"]
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["access-control-allow-origin"] == HEADERS["Origin"]
    credentials = fake_service.register.call_args.args[0]
    assert credentials.password.get_secret_value() == BODY["password"]


@pytest.mark.parametrize(
    "body",
    [
        {"username": "ab", "password": BODY["password"]},
        {"username": "Алиса", "password": BODY["password"]},
        {"username": "Alice", "password": "short"},
        {**BODY, "email": "not-supported@example.test"},
    ],
)
def test_invalid_registration_does_not_call_business_method(
    registration_app: FastAPI, fake_service: SimpleNamespace, body: dict
) -> None:
    with TestClient(registration_app) as client:
        response = client.post("/api/v1/auth/register", headers=HEADERS, json=body)
    assert response.status_code == 422
    assert response.json()["code"] == "validation_error"
    assert BODY["password"] not in response.text
    assert "set-cookie" not in response.headers
    fake_service.register.assert_not_awaited()


def test_csrf_failure_prevents_service_dependency_creation(
    registration_app: FastAPI,
) -> None:
    calls = []

    def forbidden_service() -> None:
        calls.append("service")
        raise AssertionError("Service must not be constructed when CSRF fails")

    registration_app.dependency_overrides[get_auth_service] = forbidden_service
    with TestClient(registration_app) as client:
        response = client.post("/api/v1/auth/register", json=BODY)
    assert response.status_code == 403
    assert response.json()["code"] == "csrf_failed"
    assert calls == []


def test_username_conflict_uses_existing_handler(
    registration_app: FastAPI, fake_service: SimpleNamespace
) -> None:
    fake_service.register.side_effect = ConflictError
    with TestClient(registration_app) as client:
        response = client.post("/api/v1/auth/register", headers=HEADERS, json=BODY)
    assert response.status_code == 409
    assert response.json() == {
        "code": "conflict",
        "message": "A resource with these details already exists.",
    }
    assert "set-cookie" not in response.headers


def test_openapi_documents_registration(registration_app: FastAPI) -> None:
    operation = registration_app.openapi()["paths"]["/api/v1/auth/register"]["post"]
    assert set(operation["responses"]) >= {"201", "403", "409", "422", "500"}
    assert operation["responses"]["201"]["content"]["application/json"]["schema"] == {
        "$ref": "#/components/schemas/AuthResponse"
    }


@pytest.mark.anyio
async def test_service_registers_user_and_session_with_explicit_commit(
    monkeypatch: pytest.MonkeyPatch, registration_auth_settings: AuthSettings
) -> None:
    user_id = uuid4()
    uow = SimpleNamespace(
        users=SimpleNamespace(
            create_with_unique_username=AsyncMock(
                return_value=SimpleNamespace(id=user_id)
            )
        ),
        refresh_tokens=SimpleNamespace(create=AsyncMock()),
        commit=AsyncMock(),
    )
    manager = SimpleNamespace(
        create_access_token=AsyncMock(return_value="access-token"),
        access_token_ttl_seconds=75,
    )
    hash_password = AsyncMock(return_value="argon2-password-hash")
    monkeypatch.setattr("services.auth.hash_password", hash_password)
    before = datetime.now(UTC)
    tokens = await AuthService(uow, manager, registration_auth_settings).register(
        CredentialsRequest(**BODY)
    )
    after = datetime.now(UTC)
    hash_password.assert_awaited_once_with(BODY["password"])
    uow.users.create_with_unique_username.assert_awaited_once_with(
        username="Alice", password_hash="argon2-password-hash"
    )
    saved = uow.refresh_tokens.create.call_args.kwargs
    assert saved["user_id"] == user_id
    assert saved["token_hash"] == hash_refresh_token(
        tokens.refresh_token.get_secret_value()
    )
    assert (
        before + timedelta(days=7) <= saved["expires_at"] <= after + timedelta(days=7)
    )
    manager.create_access_token.assert_awaited_once_with(user_id)
    uow.commit.assert_awaited_once()
    assert tokens.expires_in == 75
    assert "access-token" not in tokens.model_dump_json()
    assert tokens.refresh_token.get_secret_value() not in repr(tokens)


@pytest.mark.anyio
@pytest.mark.parametrize("failure", ["username", "refresh", "jwt"])
async def test_service_does_not_commit_when_registration_fails(
    monkeypatch: pytest.MonkeyPatch,
    registration_auth_settings: AuthSettings,
    failure: str,
) -> None:
    uow = SimpleNamespace(
        users=SimpleNamespace(
            create_with_unique_username=AsyncMock(
                return_value=SimpleNamespace(id=uuid4())
            )
        ),
        refresh_tokens=SimpleNamespace(create=AsyncMock()),
        commit=AsyncMock(),
    )
    manager = SimpleNamespace(
        create_access_token=AsyncMock(return_value="access-token"),
        access_token_ttl_seconds=900,
    )
    monkeypatch.setattr(
        "services.auth.hash_password", AsyncMock(return_value="password-hash")
    )
    if failure == "username":
        uow.users.create_with_unique_username.side_effect = ConflictError
    elif failure == "refresh":
        uow.refresh_tokens.create.side_effect = RuntimeError("refresh failure")
    else:
        manager.create_access_token.side_effect = RuntimeError("JWT failure")
    with pytest.raises((ConflictError, RuntimeError)):
        await AuthService(uow, manager, registration_auth_settings).register(
            CredentialsRequest(**BODY)
        )
    uow.commit.assert_not_awaited()
