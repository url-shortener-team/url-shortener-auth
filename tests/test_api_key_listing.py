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
from schemas.api_keys import ApiKeyResponse
from schemas.auth import UserResponse
from services.api_keys import ApiKeyService


@pytest.mark.parametrize("empty", [True, False])
def test_listing_returns_metadata_for_verified_user(
    registration_app: FastAPI, empty: bool
) -> None:
    user = UserResponse(id=uuid4(), username="Alice", created_at=datetime.now(UTC))
    keys = (
        []
        if empty
        else [ApiKeyResponse(id=uuid4(), name="Work", created_at=datetime.now(UTC))]
    )
    service = SimpleNamespace(get_active=AsyncMock(return_value=keys))
    registration_app.dependency_overrides[get_current_user] = lambda: user
    registration_app.dependency_overrides[get_api_key_service] = lambda: service
    with TestClient(registration_app) as client:
        response = client.get("/api/v1/api-keys")
    assert response.status_code == 200
    assert response.json() == [key.model_dump(mode="json") for key in keys]
    assert response.headers["cache-control"] == "no-store"
    assert "set-cookie" not in response.headers
    service.get_active.assert_awaited_once_with(user_id=user.id)


@pytest.mark.parametrize("authorization", [None, "Bearer invalid-token"])
def test_listing_rejects_invalid_authentication_before_database_access(
    registration_app: FastAPI, authorization: str | None
) -> None:
    def forbidden_dependency() -> None:
        pytest.fail("Invalid JWT must be rejected before API key service or database")

    registration_app.dependency_overrides[get_api_key_service] = forbidden_dependency
    registration_app.dependency_overrides[get_database_settings] = forbidden_dependency
    with TestClient(registration_app) as client:
        headers = {} if authorization is None else {"Authorization": authorization}
        response = client.get("/api/v1/api-keys", headers=headers)
    assert response.status_code == 401
    assert response.json()["code"] == "unauthorized"
    assert response.headers["www-authenticate"] == "Bearer"


def test_openapi_documents_list_of_public_metadata(registration_app: FastAPI) -> None:
    operation = registration_app.openapi()["paths"]["/api/v1/api-keys"]["get"]
    assert operation["security"] == [{"HTTPBearer": []}]
    assert set(operation["responses"]) >= {"200", "401", "422", "500"}
    schema = operation["responses"]["200"]["content"]["application/json"]["schema"]
    assert schema["type"] == "array"
    assert schema["items"] == {"$ref": "#/components/schemas/ApiKeyResponse"}


@pytest.mark.anyio
async def test_service_projects_metadata_without_secrets_or_commit() -> None:
    owner = uuid4()
    record = SimpleNamespace(
        id=uuid4(),
        name="Work",
        created_at=datetime.now(UTC),
        user_id=owner,
        key_hash="private-hash",
        key="private-full-key",
        revoked_at=None,
    )
    uow = SimpleNamespace(
        api_keys=SimpleNamespace(
            get_active_by_user_id=AsyncMock(return_value=[record])
        ),
        commit=AsyncMock(),
    )
    keys = await ApiKeyService(uow).get_active(owner)
    uow.api_keys.get_active_by_user_id.assert_awaited_once_with(owner)
    assert [key.model_dump() for key in keys] == [
        {"id": record.id, "name": record.name, "created_at": record.created_at}
    ]
    uow.commit.assert_not_awaited()
