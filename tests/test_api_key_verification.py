from datetime import UTC, datetime
from secrets import compare_digest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from core.config import InternalServiceSettings
from core.dependencies import (
    get_api_key_service,
    get_database_settings,
    get_internal_service_settings,
    get_jwt_manager,
)
from core.exceptions import AuthenticationError
from schemas.api_keys import VerifyApiKeyResponse
from services.api_keys import ApiKeyService
from utils.api_keys import hash_api_key

RAW_KEY = "usk_" + "A" * 43


@pytest.fixture
def fake_service(internal_app: FastAPI) -> SimpleNamespace:
    service = SimpleNamespace(
        verify=AsyncMock(return_value=VerifyApiKeyResponse(user_id=uuid4()))
    )
    internal_app.dependency_overrides[get_api_key_service] = lambda: service
    return service


def test_internal_verification_uses_constant_time_comparison_and_no_user_jwt(
    internal_app: FastAPI,
    internal_service_settings: InternalServiceSettings,
    fake_service: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def forbidden_jwt() -> None:
        pytest.fail("Internal verification must not load a user JWT manager")

    internal_app.dependency_overrides[get_jwt_manager] = forbidden_jwt
    comparison = Mock(wraps=compare_digest)
    monkeypatch.setattr("core.dependencies.compare_digest", comparison)
    token = internal_service_settings.service_token.get_secret_value()
    with TestClient(internal_app) as client:
        response = client.post(
            "/internal/api-keys/verify",
            headers={"Authorization": f"bEaReR {token}"},
            json={"api_key": RAW_KEY},
        )
    assert response.status_code == 200
    assert response.json() == fake_service.verify.return_value.model_dump(mode="json")
    assert response.headers["cache-control"] == "no-store"
    assert "set-cookie" not in response.headers
    comparison.assert_called_once_with(token.encode(), token.encode())
    fake_service.verify.assert_awaited_once_with(RAW_KEY)
    assert RAW_KEY not in response.text and token not in response.text


@pytest.mark.parametrize(
    "case", ["missing", "empty", "no-token", "basic", "wrong", "duplicate", "unicode"]
)
def test_bad_service_credentials_are_rejected_before_database_access(
    internal_app: FastAPI, internal_service_settings: InternalServiceSettings, case: str
) -> None:
    def forbidden_dependency() -> None:
        pytest.fail(
            "Service authentication must finish before service creation or database access"
        )

    token = internal_service_settings.service_token.get_secret_value().encode()
    headers = {
        "missing": [],
        "empty": [(b"Authorization", b"")],
        "no-token": [(b"Authorization", b"Bearer")],
        "basic": [(b"Authorization", b"Basic " + token)],
        "wrong": [(b"Authorization", b"Bearer wrong-service-token")],
        "duplicate": [
            (b"Authorization", b"Bearer " + token),
            (b"Authorization", b"Bearer " + token),
        ],
        "unicode": [(b"Authorization", b"Bearer \xff")],
    }[case]
    internal_app.dependency_overrides[get_api_key_service] = forbidden_dependency
    internal_app.dependency_overrides[get_database_settings] = forbidden_dependency
    if case not in {"wrong", "unicode"}:
        internal_app.dependency_overrides[get_internal_service_settings] = (
            forbidden_dependency
        )
    with TestClient(internal_app) as client:
        response = client.post(
            "/internal/api-keys/verify", headers=headers, json={"api_key": RAW_KEY}
        )
    assert response.status_code == 401
    assert response.json() == {
        "code": "unauthorized",
        "message": "Authentication is required.",
    }
    assert response.headers["www-authenticate"] == "Bearer"
    assert RAW_KEY not in response.text


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"api_key": ""},
        {"api_key": 123},
        {"api_key": RAW_KEY, "user_id": str(uuid4())},
    ],
)
def test_invalid_internal_body_does_not_call_verification(
    internal_app: FastAPI,
    internal_service_settings: InternalServiceSettings,
    fake_service: SimpleNamespace,
    body: dict,
) -> None:
    token = internal_service_settings.service_token.get_secret_value()
    with TestClient(internal_app) as client:
        response = client.post(
            "/internal/api-keys/verify",
            headers={"Authorization": f"Bearer {token}"},
            json=body,
        )
    assert response.status_code == 422
    assert response.json()["code"] == "validation_error"
    assert RAW_KEY not in response.text
    fake_service.verify.assert_not_awaited()


def test_missing_internal_configuration_fails_closed_without_database(
    internal_app: FastAPI,
) -> None:
    def missing_configuration() -> InternalServiceSettings:
        return InternalServiceSettings(_env_file=None, service_token="")

    def forbidden_database() -> None:
        pytest.fail("Missing service configuration must not allow database access")

    internal_app.dependency_overrides[get_internal_service_settings] = (
        missing_configuration
    )
    internal_app.dependency_overrides[get_database_settings] = forbidden_database
    with TestClient(internal_app, raise_server_exceptions=False) as client:
        response = client.post(
            "/internal/api-keys/verify",
            headers={"Authorization": "Bearer arbitrary-token"},
            json={"api_key": RAW_KEY},
        )
    assert response.status_code == 500
    assert response.json()["code"] == "internal_error"
    assert RAW_KEY not in response.text and "arbitrary-token" not in response.text


def test_internal_openapi_uses_service_authentication_without_user_jwt(
    internal_app: FastAPI,
) -> None:
    schema = internal_app.openapi()
    operation = schema["paths"]["/internal/api-keys/verify"]["post"]
    assert operation["security"] == [{"InternalServiceBearer": []}]
    auth = schema["components"]["securitySchemes"]["InternalServiceBearer"]
    assert auth["type"] == "http" and auth["scheme"] == "bearer"
    assert "bearerFormat" not in auth
    assert schema["paths"]["/api/v1/api-keys"]["post"]["security"] == [
        {"HTTPBearer": []}
    ]
    assert set(operation["responses"]) >= {"200", "401", "422", "500"}
    assert operation["responses"]["200"]["content"]["application/json"]["schema"] == {
        "$ref": "#/components/schemas/VerifyApiKeyResponse"
    }


@pytest.mark.anyio
@pytest.mark.parametrize(
    "raw_key",
    [
        "",
        "unknown",
        "usk_" + "A" * 42,
        "usk_" + "A" * 44,
        "USK_" + "A" * 43,
        " " + RAW_KEY,
        RAW_KEY + " ",
        "usk_" + "\ud800" * 43,
    ],
)
async def test_malformed_api_key_is_unauthorized_before_query(raw_key: str) -> None:
    uow = SimpleNamespace(
        api_keys=SimpleNamespace(find_by_hash=AsyncMock()), commit=AsyncMock()
    )
    with pytest.raises(AuthenticationError):
        await ApiKeyService(uow).verify(raw_key)
    uow.api_keys.find_by_hash.assert_not_awaited()
    uow.commit.assert_not_awaited()


@pytest.mark.anyio
@pytest.mark.parametrize("state", ["active", "unknown", "revoked"])
async def test_service_returns_owner_only_for_active_key_without_commit(
    state: str,
) -> None:
    owner = uuid4()
    key = (
        None
        if state == "unknown"
        else SimpleNamespace(
            user_id=owner, revoked_at=datetime.now(UTC) if state == "revoked" else None
        )
    )
    uow = SimpleNamespace(
        api_keys=SimpleNamespace(find_by_hash=AsyncMock(return_value=key)),
        commit=AsyncMock(),
    )
    if state == "active":
        response = await ApiKeyService(uow).verify(RAW_KEY)
        assert response.model_dump() == {"user_id": owner}
    else:
        with pytest.raises(AuthenticationError):
            await ApiKeyService(uow).verify(RAW_KEY)
    uow.api_keys.find_by_hash.assert_awaited_once_with(hash_api_key(RAW_KEY))
    uow.commit.assert_not_awaited()
