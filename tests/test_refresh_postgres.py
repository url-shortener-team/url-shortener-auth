import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from httpx2 import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine

from core.config import DatabaseSettings
from core.dependencies import get_database_settings, get_jwt_manager
from db.models.refresh_token import RefreshToken
from db.repositories.refresh_tokens import RefreshTokenRepository
from db.session import create_session_factory
from db.uow import UnitOfWork
from utils.tokens import JWTManager, generate_refresh_token, hash_refresh_token

pytestmark = [pytest.mark.anyio, pytest.mark.postgres]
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
        headers=HEADERS,
    ) as http_client:
        yield http_client


@pytest.fixture
async def existing_session(postgres_engine: AsyncEngine) -> SimpleNamespace:
    raw_token = generate_refresh_token()
    async with UnitOfWork(create_session_factory(postgres_engine)) as uow:
        user = await uow.users.create(username="Alice", github_user_id=123)
        token = await uow.refresh_tokens.create(
            user_id=user.id,
            token_hash=hash_refresh_token(raw_token),
            expires_at=datetime.now(UTC) + timedelta(days=1),
        )
        result = SimpleNamespace(
            user_id=user.id, token_id=token.id, raw_token=raw_token
        )
        await uow.commit()
    return result


async def test_refresh_rotates_and_extends_session_from_now(
    client: AsyncClient, postgres_engine: AsyncEngine, existing_session: SimpleNamespace
) -> None:
    original_access = await get_jwt_manager().create_access_token(
        existing_session.user_id
    )
    client.cookies.set("refresh_token", existing_session.raw_token, path="/api/v1/auth")
    before = datetime.now(UTC)
    response = await client.post(
        "/api/v1/auth/refresh", headers={"Authorization": "Bearer expired-access-token"}
    )
    after = datetime.now(UTC)
    assert response.status_code == 200, response.text
    assert set(response.json()) == {"access_token", "token_type", "expires_in"}
    assert response.json()["token_type"] == "bearer"
    assert response.json()["expires_in"] == 900
    refresh_cookie = response.cookies.get("refresh_token")
    assert refresh_cookie and refresh_cookie != existing_session.raw_token
    assert refresh_cookie not in response.text
    claims = await get_jwt_manager().decode_access_token(
        response.json()["access_token"]
    )
    assert claims.sub == existing_session.user_id
    async with create_session_factory(postgres_engine)() as session:
        tokens = (await session.scalars(select(RefreshToken))).all()
        assert len(tokens) == 2
        old = next(token for token in tokens if token.id == existing_session.token_id)
        new = next(token for token in tokens if token.id != existing_session.token_id)
        assert before <= old.revoked_at <= after
        assert old.token_hash == hash_refresh_token(existing_session.raw_token)
        assert new.token_hash == hash_refresh_token(refresh_cookie)
        assert new.user_id == existing_session.user_id and new.revoked_at is None
        assert before + timedelta(days=7) <= new.expires_at <= after + timedelta(days=7)
    replay = await client.post(
        "/api/v1/auth/refresh",
        headers={"Cookie": f"refresh_token={existing_session.raw_token}"},
    )
    assert replay.status_code == 401 and "set-cookie" not in replay.headers
    for access in (original_access, response.json()["access_token"]):
        profile = await client.get(
            "/api/v1/auth/me", headers={"Authorization": f"Bearer {access}"}
        )
        assert profile.status_code == 200
    second_refresh = await client.post(
        "/api/v1/auth/refresh", headers={"Cookie": f"refresh_token={refresh_cookie}"}
    )
    assert second_refresh.status_code == 200
    assert second_refresh.cookies.get("refresh_token") != refresh_cookie


@pytest.mark.parametrize("state", ["unknown", "expired", "revoked"])
async def test_invalid_refresh_keeps_records_and_creates_no_new_session(
    client: AsyncClient,
    postgres_engine: AsyncEngine,
    existing_session: SimpleNamespace,
    state: str,
) -> None:
    async with UnitOfWork(create_session_factory(postgres_engine)) as uow:
        token = await uow.refresh_tokens.get_by_id(existing_session.token_id)
        if state == "expired":
            token.expires_at = datetime.now(UTC) - timedelta(seconds=1)
        elif state == "revoked":
            await uow.refresh_tokens.revoke(token.id, revoked_at=datetime.now(UTC))
        await uow.commit()
    raw_token = (
        generate_refresh_token() if state == "unknown" else existing_session.raw_token
    )
    response = await client.post(
        "/api/v1/auth/refresh", headers={"Cookie": f"refresh_token={raw_token}"}
    )
    assert response.status_code == 401
    assert response.json() == {
        "code": "unauthorized",
        "message": "Authentication is required.",
    }
    assert "set-cookie" not in response.headers
    async with create_session_factory(postgres_engine)() as session:
        tokens = (await session.scalars(select(RefreshToken))).all()
        assert len(tokens) == 1
        assert tokens[0].id == existing_session.token_id
        assert (tokens[0].revoked_at is not None) == (state == "revoked")


@pytest.mark.parametrize("failure", ["revoke", "refresh", "jwt", "commit"])
async def test_failed_rotation_rolls_back_and_old_token_can_be_retried(
    client: AsyncClient,
    postgres_engine: AsyncEngine,
    existing_session: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
    failure: str,
) -> None:
    original_create = RefreshTokenRepository.create
    original_revoke = RefreshTokenRepository.revoke

    async def failed_create(self: RefreshTokenRepository, **values: object) -> None:
        await original_create(self, **values)
        raise RuntimeError("private-refresh-details")

    async def failed_revoke(
        self: RefreshTokenRepository, *args: object, **kwargs: object
    ) -> None:
        await original_revoke(self, *args, **kwargs)
        raise RuntimeError("private-revoke-details")

    async def fail(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("private-token-and-commit-details")

    headers = {"Cookie": f"refresh_token={existing_session.raw_token}"}
    with monkeypatch.context() as faults:
        if failure == "revoke":
            faults.setattr(RefreshTokenRepository, "revoke", failed_revoke)
        elif failure == "refresh":
            faults.setattr(RefreshTokenRepository, "create", failed_create)
        elif failure == "jwt":
            faults.setattr(JWTManager, "create_access_token", fail)
        else:
            faults.setattr(UnitOfWork, "commit", fail)
        response = await client.post("/api/v1/auth/refresh", headers=headers)
    assert response.status_code == 500
    assert response.json()["code"] == "internal_error"
    assert "private-" not in response.text and "set-cookie" not in response.headers
    async with create_session_factory(postgres_engine)() as session:
        tokens = (await session.scalars(select(RefreshToken))).all()
        assert len(tokens) == 1 and tokens[0].id == existing_session.token_id
        assert tokens[0].revoked_at is None
    retried = await client.post("/api/v1/auth/refresh", headers=headers)
    assert retried.status_code == 200, retried.text


async def test_concurrent_refresh_with_same_token_has_only_one_winner(
    client: AsyncClient,
    postgres_engine: AsyncEngine,
    existing_session: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    original = RefreshTokenRepository.find_by_hash_for_update
    gate = asyncio.Event()
    arrived = 0

    async def simultaneous(
        self: RefreshTokenRepository, token_hash: str
    ) -> RefreshToken | None:
        nonlocal arrived
        arrived += 1
        if arrived == 2:
            gate.set()
        await asyncio.wait_for(gate.wait(), timeout=10)
        return await original(self, token_hash)

    monkeypatch.setattr(RefreshTokenRepository, "find_by_hash_for_update", simultaneous)
    headers = {"Cookie": f"refresh_token={existing_session.raw_token}"}
    responses = await asyncio.gather(
        client.post("/api/v1/auth/refresh", headers=headers),
        client.post("/api/v1/auth/refresh", headers=headers),
    )
    assert arrived == 2
    assert sorted(response.status_code for response in responses) == [200, 401]
    winner = next(response for response in responses if response.status_code == 200)
    loser = next(response for response in responses if response.status_code == 401)
    assert "set-cookie" not in loser.headers
    refresh = winner.cookies.get("refresh_token")
    async with create_session_factory(postgres_engine)() as session:
        tokens = (await session.scalars(select(RefreshToken))).all()
        assert len(tokens) == 2
        assert sum(token.revoked_at is None for token in tokens) == 1
        active = next(token for token in tokens if token.revoked_at is None)
        assert active.token_hash == hash_refresh_token(refresh)
        assert active.user_id == existing_session.user_id
