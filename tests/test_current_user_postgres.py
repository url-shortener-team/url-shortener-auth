from collections.abc import AsyncIterator
from uuid import uuid4

import pytest
from fastapi import FastAPI
from httpx2 import ASGITransport, AsyncClient
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncEngine

from core.config import DatabaseSettings
from core.dependencies import get_database_settings, get_jwt_manager
from db.models.refresh_token import RefreshToken
from db.models.user import User
from db.repositories.users import UserRepository
from db.session import create_session_factory
from db.uow import UnitOfWork

pytestmark = [pytest.mark.anyio, pytest.mark.postgres]
BODY = {"username": "Alice", "password": "example-password-for-current-user"}
HEADERS = {"Origin": "https://app.example.test", "X-CSRF-Protection": "1"}


@pytest.fixture
async def client(
    registration_app: FastAPI,
    postgres_engine: AsyncEngine,
    postgres_settings: DatabaseSettings,
) -> AsyncIterator[AsyncClient]:
    registration_app.dependency_overrides[get_database_settings] = lambda: (
        postgres_settings.model_copy(update={"db": postgres_engine.url.database})
    )
    async with AsyncClient(
        transport=ASGITransport(app=registration_app, raise_app_exceptions=False),
        base_url="https://auth.example.test",
    ) as http_client:
        yield http_client


async def test_registration_and_login_access_tokens_identify_the_same_user(
    client: AsyncClient, postgres_engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    registered = await client.post("/api/v1/auth/register", headers=HEADERS, json=BODY)
    logged_in = await client.post(
        "/api/v1/auth/login", headers=HEADERS, json={**BODY, "username": "alice"}
    )
    assert registered.status_code == 201 and logged_in.status_code == 200
    refresh = client.cookies.get("refresh_token")

    async def forbidden_commit(_self: UnitOfWork) -> None:
        pytest.fail("Reading the current user must not commit")

    monkeypatch.setattr(UnitOfWork, "commit", forbidden_commit)
    results = []
    for issued in (registered, logged_in):
        response = await client.get(
            "/api/v1/auth/me",
            headers={"Authorization": f"Bearer {issued.json()['access_token']}"},
        )
        assert response.status_code == 200, response.text
        assert set(response.json()) == {"id", "username", "created_at"}
        assert response.headers["cache-control"] == "no-store"
        assert "set-cookie" not in response.headers
        results.append(response.json())
    assert results[0] == results[1]
    assert client.cookies.get("refresh_token") == refresh
    async with create_session_factory(postgres_engine)() as session:
        user = await session.scalar(select(User))
        assert results[0] == {
            "id": str(user.id),
            "username": user.username,
            "created_at": user.created_at.isoformat().replace("+00:00", "Z"),
        }
        tokens = (await session.scalars(select(RefreshToken))).all()
        assert len(tokens) == 2 and all(token.revoked_at is None for token in tokens)


async def test_me_accepts_an_existing_github_user_and_returns_no_private_fields(
    client: AsyncClient, postgres_engine: AsyncEngine
) -> None:
    async with UnitOfWork(create_session_factory(postgres_engine)) as uow:
        user = await uow.users.create(username="GithubUser", github_user_id=123)
        user_id = user.id
        await uow.commit()
    token = await get_jwt_manager().create_access_token(user_id)
    response = await client.get(
        "/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"}
    )
    assert response.status_code == 200
    assert set(response.json()) == {"id", "username", "created_at"}
    assert response.json()["id"] == str(user_id)
    assert response.json()["username"] == "GithubUser"
    async with create_session_factory(postgres_engine)() as session:
        assert await session.scalar(select(func.count()).select_from(RefreshToken)) == 0


async def test_token_of_deleted_user_returns_401_instead_of_404(
    client: AsyncClient, postgres_engine: AsyncEngine
) -> None:
    async with UnitOfWork(create_session_factory(postgres_engine)) as uow:
        user = await uow.users.create(username="DeletedUser", github_user_id=456)
        user_id = user.id
        await uow.commit()
    token = await get_jwt_manager().create_access_token(user_id)
    async with create_session_factory(postgres_engine)() as session:
        await session.execute(delete(User).where(User.id == user_id))
        await session.commit()
    response = await client.get(
        "/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"}
    )
    assert response.status_code == 401
    assert response.json()["code"] == "unauthorized"
    assert response.headers["www-authenticate"] == "Bearer"
    assert "set-cookie" not in response.headers


async def test_me_with_valid_token_and_repository_failure_returns_safe_error(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def fail(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("private-database-details")

    monkeypatch.setattr(UserRepository, "find_by_id", fail)
    token = await get_jwt_manager().create_access_token(uuid4())
    response = await client.get(
        "/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"}
    )
    assert response.status_code == 500
    assert response.json()["code"] == "internal_error"
    assert "private-" not in response.text
    assert "set-cookie" not in response.headers
