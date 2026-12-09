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
from core.exceptions import NotFoundError
from schemas.auth import UserResponse
from services.api_keys import ApiKeyService


@pytest.fixture
def fake_context(registration_app: FastAPI) -> SimpleNamespace:
    user = UserResponse(id=uuid4(), username="Alice", created_at=datetime.now(UTC))
    service = SimpleNamespace(revoke=AsyncMock(return_value=None))
    registration_app.dependency_overrides[get_current_user] = lambda: user
    registration_app.dependency_overrides[get_api_key_service] = lambda: service
    return SimpleNamespace(user=user, service=service)


def test_revocation_returns_empty_204_for_verified_owner(
    registration_app: FastAPI, fake_context: SimpleNamespace
) -> None:
    key_id = uuid4()
    with TestClient(registration_app) as client:
        response = client.delete(f"/api/v1/api-keys/{key_id}")
    assert response.status_code == 204 and response.content == b""
    assert "content-type" not in response.headers
    assert response.headers["cache-control"] == "no-store"
    assert "set-cookie" not in response.headers
    fake_context.service.revoke.assert_awaited_once_with(
        key_id=key_id, user_id=fake_context.user.id
    )


@pytest.mark.parametrize(
    ("error", "status"),
    [(NotFoundError(), 404), (RuntimeError("private-details"), 500)],
)
def test_revocation_uses_existing_safe_error_handlers(
    registration_app: FastAPI,
    fake_context: SimpleNamespace,
    error: Exception,
    status: int,
) -> None:
    fake_context.service.revoke.side_effect = error
    with TestClient(registration_app, raise_server_exceptions=False) as client:
        response = client.delete(f"/api/v1/api-keys/{uuid4()}")
    assert response.status_code == status
    assert "private-" not in response.text
    assert "set-cookie" not in response.headers


def test_invalid_key_id_is_rejected_before_business_method(
    registration_app: FastAPI, fake_context: SimpleNamespace
) -> None:
    with TestClient(registration_app) as client:
        response = client.delete("/api/v1/api-keys/not-a-uuid")
    assert response.status_code == 422
    assert response.json()["code"] == "validation_error"
    fake_context.service.revoke.assert_not_awaited()


@pytest.mark.parametrize("authorization", [None, "Bearer invalid-token"])
def test_revocation_rejects_invalid_authentication_before_database_access(
    registration_app: FastAPI, authorization: str | None
) -> None:
    def forbidden_dependency() -> None:
        pytest.fail("Invalid JWT must be rejected before API key service or database")

    registration_app.dependency_overrides[get_api_key_service] = forbidden_dependency
    registration_app.dependency_overrides[get_database_settings] = forbidden_dependency
    with TestClient(registration_app) as client:
        headers = {} if authorization is None else {"Authorization": authorization}
        response = client.delete(f"/api/v1/api-keys/{uuid4()}", headers=headers)
    assert response.status_code == 401
    assert response.json()["code"] == "unauthorized"
    assert response.headers["www-authenticate"] == "Bearer"


def test_openapi_documents_revocation_without_response_body(
    registration_app: FastAPI,
) -> None:
    operation = registration_app.openapi()["paths"]["/api/v1/api-keys/{id}"]["delete"]
    assert operation["security"] == [{"HTTPBearer": []}]
    assert set(operation["responses"]) >= {"204", "401", "404", "422", "500"}
    assert "content" not in operation["responses"]["204"]
    parameter = next(
        parameter for parameter in operation["parameters"] if parameter["in"] == "path"
    )
    assert parameter["name"] == "id" and parameter["schema"]["format"] == "uuid"


@pytest.mark.anyio
@pytest.mark.parametrize("found", [True, False])
async def test_service_only_commits_successful_owned_revocation(found: bool) -> None:
    key_id, owner_id = uuid4(), uuid4()
    uow = SimpleNamespace(
        api_keys=SimpleNamespace(
            revoke=AsyncMock(side_effect=None if found else NotFoundError)
        ),
        commit=AsyncMock(),
    )
    if found:
        await ApiKeyService(uow).revoke(key_id, owner_id)
        uow.commit.assert_awaited_once()
    else:
        with pytest.raises(NotFoundError):
            await ApiKeyService(uow).revoke(key_id, owner_id)
        uow.commit.assert_not_awaited()
    assert uow.api_keys.revoke.call_args.args == (key_id,)
    values = uow.api_keys.revoke.call_args.kwargs
    assert values["user_id"] == owner_id and values["revoked_at"].tzinfo is UTC
