from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from core.dependencies import (
    get_api_key_service,
    get_current_user,
    get_database_settings,
)
from schemas.api_keys import CreateApiKeyRequest, CreatedApiKeyResponse
from schemas.auth import UserResponse
from services.api_keys import ApiKeyService
from utils.api_keys import hash_api_key


@pytest.fixture
def fake_context(registration_app: FastAPI) -> SimpleNamespace:
    user = UserResponse(id=uuid4(), username="Alice", created_at=datetime.now(UTC))
    created = CreatedApiKeyResponse(
        id=uuid4(), name="Work", created_at=datetime.now(UTC), key="example-api-key"
    )
    service = SimpleNamespace(create=AsyncMock(return_value=created))
    registration_app.dependency_overrides[get_current_user] = lambda: user
    registration_app.dependency_overrides[get_api_key_service] = lambda: service
    return SimpleNamespace(user=user, service=service, created=created)


def test_creation_returns_key_once_without_cookie_or_csrf(
    registration_app: FastAPI, fake_context: SimpleNamespace
) -> None:
    with TestClient(registration_app) as client:
        response = client.post("/api/v1/api-keys", json={"name": " Work "})
    assert response.status_code == 201
    assert response.json() == fake_context.created.model_dump(mode="json")
    assert response.headers["cache-control"] == "no-store"
    assert "set-cookie" not in response.headers
    fake_context.service.create.assert_awaited_once_with(
        user_id=fake_context.user.id, request=CreateApiKeyRequest(name="Work")
    )


@pytest.mark.parametrize(
    "body",
    [{"name": "   "}, {"name": "a" * 101}, {"name": "Work", "user_id": str(uuid4())}],
)
def test_invalid_creation_does_not_call_service(
    registration_app: FastAPI, fake_context: SimpleNamespace, body: dict
) -> None:
    with TestClient(registration_app) as client:
        response = client.post("/api/v1/api-keys", json=body)
    assert response.status_code == 422
    assert response.json()["code"] == "validation_error"
    fake_context.service.create.assert_not_awaited()


@pytest.mark.parametrize("authorization", [None, "Bearer invalid-token"])
def test_creation_rejects_missing_or_invalid_jwt_before_database_access(
    registration_app: FastAPI, authorization: str | None
) -> None:
    def forbidden_dependency() -> None:
        pytest.fail("Invalid JWT must be rejected before API key service or database")

    registration_app.dependency_overrides[get_api_key_service] = forbidden_dependency
    registration_app.dependency_overrides[get_database_settings] = forbidden_dependency
    with TestClient(registration_app) as client:
        headers = {} if authorization is None else {"Authorization": authorization}
        response = client.post(
            "/api/v1/api-keys", headers=headers, json={"name": "Work"}
        )
    assert response.status_code == 401
    assert response.json()["code"] == "unauthorized"
    assert response.headers["www-authenticate"] == "Bearer"


def test_openapi_documents_creation_and_user_bearer_authentication(
    registration_app: FastAPI,
) -> None:
    operation = registration_app.openapi()["paths"]["/api/v1/api-keys"]["post"]
    assert operation["security"] == [{"HTTPBearer": []}]
    assert set(operation["responses"]) >= {"201", "401", "422", "500"}
    assert operation["responses"]["201"]["content"]["application/json"]["schema"] == {
        "$ref": "#/components/schemas/CreatedApiKeyResponse"
    }


@pytest.mark.anyio
async def test_service_saves_hash_for_supplied_user_and_explicitly_commits() -> None:
    user_id = uuid4()
    record = SimpleNamespace(id=uuid4(), name="Work", created_at=datetime.now(UTC))
    uow = SimpleNamespace(
        api_keys=SimpleNamespace(create=AsyncMock(return_value=record)),
        commit=AsyncMock(),
    )
    created = await ApiKeyService(uow).create(user_id, CreateApiKeyRequest(name="Work"))
    uow.api_keys.create.assert_awaited_once_with(
        user_id=user_id, name="Work", key_hash=hash_api_key(created.key)
    )
    uow.commit.assert_awaited_once()
    assert created.id == record.id and created.created_at == record.created_at
    assert created.key not in repr(created)
