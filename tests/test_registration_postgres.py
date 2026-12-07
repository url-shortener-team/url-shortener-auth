import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import pytest
from fastapi import FastAPI
from httpx2 import ASGITransport, AsyncClient
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine

from core.config import DatabaseSettings
from core.dependencies import get_database_settings, get_jwt_manager
from db.models.refresh_token import RefreshToken
from db.models.user import User
from db.repositories.refresh_tokens import RefreshTokenRepository
from db.repositories.users import UserRepository
from db.session import create_session_factory
from db.uow import UnitOfWork
from utils.passwords import verify_password
from utils.tokens import JWTManager, hash_refresh_token

pytestmark = [pytest.mark.anyio, pytest.mark.postgres]
BODY = {"username": "Alice", "password": "example-password-for-registration"}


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


async def test_registration_persists_hashes_and_returns_valid_tokens(
    client: AsyncClient, postgres_engine: AsyncEngine
) -> None:
    before = datetime.now(UTC)
    response = await client.post("/api/v1/auth/register", json=BODY)
    after = datetime.now(UTC)
    assert response.status_code == 201, response.text
    data = response.json()
    assert set(data) == {"access_token", "token_type", "expires_in"}
    assert data["token_type"] == "bearer" and data["expires_in"] == 900
    refresh = client.cookies.get("refresh_token")
    assert refresh and refresh not in response.text
    claims = await get_jwt_manager().decode_access_token(data["access_token"])
    async with create_session_factory(postgres_engine)() as session:
        user = await session.scalar(select(User))
        token = await session.scalar(select(RefreshToken))
        assert user and token
        assert user.id == claims.sub == token.user_id
        assert user.username == "Alice" and user.github_user_id is None
        assert user.password_hash.startswith("$argon2id$")
        assert await verify_password(BODY["password"], user.password_hash)
        assert token.token_hash == hash_refresh_token(refresh)
        assert token.revoked_at is None
        assert (
            before + timedelta(days=7) <= token.expires_at <= after + timedelta(days=7)
        )


@pytest.mark.parametrize("identity", ["password", "github"])
async def test_registration_conflict_does_not_modify_existing_identity(
    client: AsyncClient, postgres_engine: AsyncEngine, identity: str
) -> None:
    async with UnitOfWork(create_session_factory(postgres_engine)) as uow:
        original = await uow.users.create(
            username="Alice",
            password_hash="original-password-hash" if identity == "password" else None,
            github_user_id=123 if identity == "github" else None,
        )
        original_id = original.id
        await uow.commit()
    response = await client.post(
        "/api/v1/auth/register", json={**BODY, "username": "alice"}
    )
    assert response.status_code == 409
    assert "set-cookie" not in response.headers
    async with create_session_factory(postgres_engine)() as session:
        user = await session.get(User, original_id)
        assert user.username == "Alice"
        assert user.password_hash == (
            "original-password-hash" if identity == "password" else None
        )
        assert user.github_user_id == (123 if identity == "github" else None)
        assert await session.scalar(select(func.count()).select_from(User)) == 1
        assert await session.scalar(select(func.count()).select_from(RefreshToken)) == 0


async def test_concurrent_registrations_have_one_winner(
    client: AsyncClient, postgres_engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = UserRepository.create_with_unique_username
    gate = asyncio.Event()
    arrived = 0

    async def simultaneous(self: UserRepository, **values: object) -> User:
        nonlocal arrived
        arrived += 1
        if arrived == 2:
            gate.set()
        await asyncio.wait_for(gate.wait(), timeout=10)
        return await original(self, **values)

    monkeypatch.setattr(UserRepository, "create_with_unique_username", simultaneous)
    responses = await asyncio.gather(
        client.post("/api/v1/auth/register", json={**BODY, "username": "Alice"}),
        client.post("/api/v1/auth/register", json={**BODY, "username": "alice"}),
    )
    assert sorted(response.status_code for response in responses) == [201, 409]
    assert arrived == 2
    winner = next(response for response in responses if response.status_code == 201)
    claims = await get_jwt_manager().decode_access_token(winner.json()["access_token"])
    async with create_session_factory(postgres_engine)() as session:
        assert await session.scalar(select(func.count()).select_from(User)) == 1
        assert await session.scalar(select(func.count()).select_from(RefreshToken)) == 1
        token = await session.scalar(select(RefreshToken))
        assert token.user_id == claims.sub


@pytest.mark.parametrize("failure", ["refresh", "jwt", "commit"])
async def test_registration_rolls_back_user_and_session_on_failure(
    client: AsyncClient,
    postgres_engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
    failure: str,
) -> None:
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
    response = await client.post("/api/v1/auth/register", json=BODY)
    assert response.status_code == 500
    assert response.json()["code"] == "internal_error"
    assert "private-" not in response.text
    assert "set-cookie" not in response.headers
    async with create_session_factory(postgres_engine)() as session:
        assert await session.scalar(select(func.count()).select_from(User)) == 0
        assert await session.scalar(select(func.count()).select_from(RefreshToken)) == 0


async def test_unique_username_insert_does_not_mask_other_database_errors(
    postgres_engine: AsyncEngine,
) -> None:
    with pytest.raises(IntegrityError):
        async with UnitOfWork(create_session_factory(postgres_engine)) as uow:
            await uow.users.create_with_unique_username(username="NoCredentials")
