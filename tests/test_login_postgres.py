from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import pytest
from fastapi import FastAPI
from httpx2 import ASGITransport, AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncEngine

from core.config import DatabaseSettings
from core.dependencies import get_database_settings, get_jwt_manager
from db.models.refresh_token import RefreshToken
from db.models.user import User
from db.repositories.refresh_tokens import RefreshTokenRepository
from db.session import create_session_factory
from db.uow import UnitOfWork
from utils.passwords import hash_password, verify_password
from utils.tokens import JWTManager, hash_refresh_token

pytestmark = [pytest.mark.anyio, pytest.mark.postgres]
BODY = {"username": "Alice", "password": "  Exämple password for login  "}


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
        headers={"Origin": "https://app.example.test", "X-CSRF-Protection": "1"},
    ) as http_client:
        yield http_client


@pytest.mark.parametrize("username", ["Alice", "alice", "ALICE"])
async def test_login_creates_an_independent_session_for_existing_user(
    client: AsyncClient, postgres_engine: AsyncEngine, username: str
) -> None:
    registered = await client.post("/api/v1/auth/register", json=BODY)
    assert registered.status_code == 201
    previous_refresh = client.cookies.get("refresh_token")
    previous_claims = await get_jwt_manager().decode_access_token(
        registered.json()["access_token"]
    )
    before = datetime.now(UTC)
    response = await client.post(
        "/api/v1/auth/login", json={**BODY, "username": username}
    )
    after = datetime.now(UTC)
    assert response.status_code == 200, response.text
    data = response.json()
    assert set(data) == {"access_token", "token_type", "expires_in"}
    assert data["token_type"] == "bearer" and data["expires_in"] == 900
    refresh = client.cookies.get("refresh_token")
    assert refresh and refresh != previous_refresh and refresh not in response.text
    claims = await get_jwt_manager().decode_access_token(data["access_token"])
    assert claims.sub == previous_claims.sub
    async with create_session_factory(postgres_engine)() as session:
        assert await session.scalar(select(func.count()).select_from(User)) == 1
        user = await session.get(User, claims.sub)
        assert user.username == "Alice"
        assert await verify_password(BODY["password"], user.password_hash)
        tokens = (await session.scalars(select(RefreshToken))).all()
        assert len(tokens) == 2 and all(token.revoked_at is None for token in tokens)
        assert {token.token_hash for token in tokens} == {
            hash_refresh_token(previous_refresh),
            hash_refresh_token(refresh),
        }
        new_token = next(
            token for token in tokens if token.token_hash == hash_refresh_token(refresh)
        )
        assert new_token.user_id == user.id
        assert (
            before + timedelta(days=7)
            <= new_token.expires_at
            <= after + timedelta(days=7)
        )


@pytest.mark.parametrize(
    "failure", ["unknown", "wrong-password", "github-only", "broken-hash"]
)
async def test_invalid_credentials_have_identical_responses_and_no_session(
    client: AsyncClient, postgres_engine: AsyncEngine, failure: str
) -> None:
    password_hash = None
    if failure == "wrong-password":
        password_hash = await hash_password(BODY["password"])
    elif failure == "broken-hash":
        password_hash = "invalid-argon2-hash"
    if failure != "unknown":
        async with UnitOfWork(create_session_factory(postgres_engine)) as uow:
            await uow.users.create(
                username="Alice",
                password_hash=password_hash,
                github_user_id=123 if failure == "github-only" else None,
            )
            await uow.commit()
    response = await client.post(
        "/api/v1/auth/login",
        json={**BODY, "username": "alice", "password": BODY["password"].strip()},
    )
    assert response.status_code == 401
    assert response.json() == {
        "code": "unauthorized",
        "message": "Authentication is required.",
    }
    assert response.headers["www-authenticate"] == "Bearer"
    assert "set-cookie" not in response.headers
    assert BODY["password"].strip() not in response.text
    async with create_session_factory(postgres_engine)() as session:
        assert await session.scalar(select(func.count()).select_from(User)) == (
            0 if failure == "unknown" else 1
        )
        assert await session.scalar(select(func.count()).select_from(RefreshToken)) == 0
        if failure != "unknown":
            user = await session.scalar(select(User))
            assert user.username == "Alice" and user.password_hash == password_hash


@pytest.mark.parametrize("failure", ["refresh", "jwt", "commit"])
async def test_login_rolls_back_session_when_token_creation_or_commit_fails(
    client: AsyncClient,
    postgres_engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
    failure: str,
) -> None:
    password_hash = await hash_password(BODY["password"])
    async with UnitOfWork(create_session_factory(postgres_engine)) as uow:
        user = await uow.users.create(username="Alice", password_hash=password_hash)
        user_id = user.id
        await uow.commit()
    original = RefreshTokenRepository.create

    async def failed_refresh(self: RefreshTokenRepository, **values: object) -> None:
        await original(self, **values)
        raise RuntimeError("private-refresh-details")

    async def fail(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("private-token-and-commit-details")

    if failure == "refresh":
        monkeypatch.setattr(RefreshTokenRepository, "create", failed_refresh)
    elif failure == "jwt":
        monkeypatch.setattr(JWTManager, "create_access_token", fail)
    else:
        monkeypatch.setattr(UnitOfWork, "commit", fail)
    response = await client.post("/api/v1/auth/login", json=BODY)
    assert response.status_code == 500
    assert response.json()["code"] == "internal_error"
    assert "private-" not in response.text
    assert "set-cookie" not in response.headers
    async with create_session_factory(postgres_engine)() as session:
        assert await session.scalar(select(func.count()).select_from(User)) == 1
        user = await session.get(User, user_id)
        assert user.password_hash == password_hash and user.username == "Alice"
        assert await session.scalar(select(func.count()).select_from(RefreshToken)) == 0
