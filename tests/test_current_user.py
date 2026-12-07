from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import jwt
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from core.config import AuthSettings, JWTSettings
from core.dependencies import get_auth_service, get_database_settings, get_jwt_manager
from core.exceptions import AuthenticationError
from schemas.auth import UserResponse
from services.auth import AuthService


def signed_token(settings: JWTSettings, **overrides: object) -> str:
    now = int(datetime.now(UTC).timestamp())
    return jwt.encode(
        {
            "sub": str(uuid4()),
            "iss": settings.issuer,
            "aud": settings.audience,
            "iat": now,
            "exp": now + 900,
            **overrides,
        },
        settings.private_key.get_secret_value(),
        algorithm="RS256",
    )


@pytest.mark.parametrize(
    "headers",
    [
        [],
        [("Authorization", "")],
        [("Authorization", "Bearer")],
        [("Authorization", "Bearer ")],
        [("Authorization", "Basic invalid-token")],
        [("Authorization", "Bearer first"), ("Authorization", "Bearer second")],
    ],
)
def test_invalid_authorization_header_does_not_load_keys_or_database(
    registration_app: FastAPI, headers: list[tuple[str, str]]
) -> None:
    def forbidden_dependency() -> None:
        pytest.fail("Invalid authorization must be rejected before keys or database")

    registration_app.dependency_overrides[get_jwt_manager] = forbidden_dependency
    registration_app.dependency_overrides[get_database_settings] = forbidden_dependency
    with TestClient(registration_app) as client:
        response = client.get("/api/v1/auth/me", headers=headers)
    assert response.status_code == 401
    assert response.json() == {
        "code": "unauthorized",
        "message": "Authentication is required.",
    }
    assert response.headers["www-authenticate"] == "Bearer"
    assert "set-cookie" not in response.headers


@pytest.mark.parametrize(
    "failure",
    ["malformed", "signature", "expired", "issuer", "audience", "subject", "algorithm"],
)
def test_invalid_access_token_is_rejected_before_database_access(
    registration_app: FastAPI, registration_jwt_settings: JWTSettings, failure: str
) -> None:
    def forbidden_database() -> None:
        pytest.fail("Invalid JWT must be rejected before database access")

    registration_app.dependency_overrides[get_database_settings] = forbidden_database
    overrides = {}
    now = int(datetime.now(UTC).timestamp())
    if failure == "expired":
        overrides = {"iat": now - 120, "exp": now - 60}
    elif failure == "issuer":
        overrides = {"iss": "another-issuer"}
    elif failure == "audience":
        overrides = {"aud": "another-api"}
    elif failure == "subject":
        overrides = {"sub": "not-a-uuid"}
    token = signed_token(registration_jwt_settings, **overrides)
    if failure == "malformed":
        token = "invalid-token"
    elif failure == "signature":
        parts = token.split(".")
        parts[2] = ("A" if parts[2][0] != "A" else "B") + parts[2][1:]
        token = ".".join(parts)
    elif failure == "algorithm":
        token = jwt.encode({"sub": str(uuid4())}, key="", algorithm="none")
    with TestClient(registration_app) as client:
        response = client.get(
            "/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"}
        )
    assert response.status_code == 401
    assert response.json()["code"] == "unauthorized"
    assert response.headers["www-authenticate"] == "Bearer"
    assert token not in response.text


def test_me_uses_verified_subject_and_requires_no_csrf_headers(
    registration_app: FastAPI, registration_jwt_settings: JWTSettings
) -> None:
    user = UserResponse(id=uuid4(), username="Alice", created_at=datetime.now(UTC))
    service = SimpleNamespace(get_current_user=AsyncMock(return_value=user))
    registration_app.dependency_overrides[get_auth_service] = lambda: service
    token = signed_token(registration_jwt_settings, sub=str(user.id))
    with TestClient(registration_app) as client:
        response = client.get(
            "/api/v1/auth/me", headers={"Authorization": f"bEaReR {token}"}
        )
    assert response.status_code == 200
    assert response.json() == user.model_dump(mode="json")
    assert response.headers["cache-control"] == "no-store"
    assert "set-cookie" not in response.headers
    service.get_current_user.assert_awaited_once_with(user.id)


def test_me_does_not_authenticate_using_query_or_cookies(
    registration_app: FastAPI, registration_jwt_settings: JWTSettings
) -> None:
    token = signed_token(registration_jwt_settings)
    with TestClient(registration_app) as client:
        client.cookies.set("access_token", token)
        client.cookies.set("refresh_token", "existing-refresh-token")
        response = client.get("/api/v1/auth/me", params={"access_token": token})
    assert response.status_code == 401
    assert "set-cookie" not in response.headers


def test_openapi_requires_bearer_only_on_protected_operations(
    registration_app: FastAPI,
) -> None:
    schema = registration_app.openapi()
    operation = schema["paths"]["/api/v1/auth/me"]["get"]
    assert operation["security"] == [{"HTTPBearer": []}]
    assert schema["components"]["securitySchemes"]["HTTPBearer"] == {
        "type": "http",
        "scheme": "bearer",
        "bearerFormat": "JWT",
    }
    assert set(operation["responses"]) >= {"200", "401", "422", "500"}
    assert operation["responses"]["200"]["content"]["application/json"]["schema"] == {
        "$ref": "#/components/schemas/UserResponse"
    }
    for path in ("/api/v1/auth/register", "/api/v1/auth/login"):
        assert not schema["paths"][path]["post"].get("security")


@pytest.mark.anyio
async def test_missing_current_user_is_an_authentication_error(
    registration_auth_settings: AuthSettings,
) -> None:
    user_id = uuid4()
    uow = SimpleNamespace(
        users=SimpleNamespace(find_by_id=AsyncMock(return_value=None)),
        commit=AsyncMock(),
    )
    with pytest.raises(AuthenticationError):
        await AuthService(
            uow, SimpleNamespace(), registration_auth_settings
        ).get_current_user(user_id)
    uow.users.find_by_id.assert_awaited_once_with(user_id)
    uow.commit.assert_not_awaited()
