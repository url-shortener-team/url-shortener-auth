import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from httpx2 import ASGITransport, AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncEngine

from core.config import DatabaseSettings
from core.dependencies import get_database_settings
from db.models.refresh_token import RefreshToken
from db.models.user import User
from db.repositories.refresh_tokens import RefreshTokenRepository
from db.session import create_session_factory
from db.uow import UnitOfWork
from utils.tokens import generate_refresh_token, hash_refresh_token

pytestmark = [pytest.mark.anyio, pytest.mark.postgres]
HEADERS = {"Origin": "https://app.example.test", "X-CSRF-Protection": "1"}
BODY = {"username": "Alice", "password": "example-password-for-session-lifecycle"}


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
        result = SimpleNamespace(token_id=token.id, raw_token=raw_token)
        await uow.commit()
    return result


@pytest.mark.parametrize("state", ["active", "expired", "revoked"])
async def test_logout_revokes_known_token_and_repeated_logout_keeps_revocation_time(
    client: AsyncClient,
    postgres_engine: AsyncEngine,
    existing_session: SimpleNamespace,
    state: str,
) -> None:
    previous_revocation = datetime.now(UTC) - timedelta(days=1)
    async with UnitOfWork(create_session_factory(postgres_engine)) as uow:
        token = await uow.refresh_tokens.get_by_id(existing_session.token_id)
        if state == "expired":
            token.expires_at = datetime.now(UTC) - timedelta(seconds=1)
        elif state == "revoked":
            await uow.refresh_tokens.revoke(token.id, revoked_at=previous_revocation)
        await uow.commit()
    headers = {"Cookie": f"refresh_token={existing_session.raw_token}"}
    before = datetime.now(UTC)
    response = await client.post("/api/v1/auth/logout", headers=headers)
    after = datetime.now(UTC)
    assert response.status_code == 204 and response.content == b""
    async with create_session_factory(postgres_engine)() as session:
        token = await session.get(RefreshToken, existing_session.token_id)
        revoked_at = token.revoked_at
        if state == "revoked":
            assert revoked_at == previous_revocation
        else:
            assert before <= revoked_at <= after
    repeated = await client.post("/api/v1/auth/logout", headers=headers)
    assert repeated.status_code == 204
    async with create_session_factory(postgres_engine)() as session:
        tokens = (await session.scalars(select(RefreshToken))).all()
        assert len(tokens) == 1 and tokens[0].revoked_at == revoked_at
    rejected_refresh = await client.post("/api/v1/auth/refresh", headers=headers)
    assert rejected_refresh.status_code == 401


async def test_unknown_cookie_does_not_revoke_another_session(
    client: AsyncClient, postgres_engine: AsyncEngine, existing_session: SimpleNamespace
) -> None:
    response = await client.post(
        "/api/v1/auth/logout", headers={"Cookie": "refresh_token=unknown-token"}
    )
    assert response.status_code == 401
    assert response.json()["code"] == "unauthorized"
    assert "set-cookie" not in response.headers
    async with create_session_factory(postgres_engine)() as session:
        token = await session.get(RefreshToken, existing_session.token_id)
        assert token.revoked_at is None


@pytest.mark.parametrize("failure", ["revoke", "commit"])
async def test_logout_failure_rolls_back_revocation_and_can_be_retried(
    client: AsyncClient,
    postgres_engine: AsyncEngine,
    existing_session: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
    failure: str,
) -> None:
    original_revoke = RefreshTokenRepository.revoke

    async def failed_revoke(
        self: RefreshTokenRepository, *args: object, **kwargs: object
    ) -> None:
        await original_revoke(self, *args, **kwargs)
        raise RuntimeError("private-revoke-details")

    async def fail(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("private-commit-details")

    headers = {"Cookie": f"refresh_token={existing_session.raw_token}"}
    with monkeypatch.context() as faults:
        if failure == "revoke":
            faults.setattr(RefreshTokenRepository, "revoke", failed_revoke)
        else:
            faults.setattr(UnitOfWork, "commit", fail)
        response = await client.post("/api/v1/auth/logout", headers=headers)
    assert response.status_code == 500
    assert "private-" not in response.text and "set-cookie" not in response.headers
    async with create_session_factory(postgres_engine)() as session:
        token = await session.get(RefreshToken, existing_session.token_id)
        assert token.revoked_at is None
    retried = await client.post("/api/v1/auth/logout", headers=headers)
    assert retried.status_code == 204


async def test_session_lifecycle_and_logout_affects_only_current_refresh_token(
    client: AsyncClient, postgres_engine: AsyncEngine
) -> None:
    registered = await client.post("/api/v1/auth/register", json=BODY)
    assert registered.status_code == 201
    first_refresh = registered.cookies.get("refresh_token")
    profile = await client.get(
        "/api/v1/auth/me",
        headers={"Authorization": f"Bearer {registered.json()['access_token']}"},
    )
    assert profile.status_code == 200 and profile.json()["username"] == "Alice"
    logged_in = await client.post(
        "/api/v1/auth/login", json={**BODY, "username": "alice"}
    )
    assert logged_in.status_code == 200
    refreshed = await client.post("/api/v1/auth/refresh")
    assert refreshed.status_code == 200
    current_refresh = refreshed.cookies.get("refresh_token")
    assert current_refresh != logged_in.cookies.get("refresh_token")
    logged_out = await client.post("/api/v1/auth/logout")
    assert logged_out.status_code == 204 and logged_out.content == b""
    assert client.cookies.get("refresh_token") is None
    for headers in ({}, {"Cookie": f"refresh_token={current_refresh}"}):
        rejected = await client.post("/api/v1/auth/refresh", headers=headers)
        assert rejected.status_code == 401
    async with create_session_factory(postgres_engine)() as session:
        assert await session.scalar(select(func.count()).select_from(User)) == 1
        tokens = (await session.scalars(select(RefreshToken))).all()
        assert len(tokens) == 3
        assert sum(token.revoked_at is None for token in tokens) == 1
        active = next(token for token in tokens if token.revoked_at is None)
        assert active.token_hash == hash_refresh_token(first_refresh)
    profile_after_logout = await client.get(
        "/api/v1/auth/me",
        headers={"Authorization": f"Bearer {refreshed.json()['access_token']}"},
    )
    assert profile_after_logout.status_code == 200
    assert profile_after_logout.json() == profile.json()
    other_session = await client.post(
        "/api/v1/auth/refresh", headers={"Cookie": f"refresh_token={first_refresh}"}
    )
    assert other_session.status_code == 200
    login_after_logout = await client.post("/api/v1/auth/login", json=BODY)
    assert login_after_logout.status_code == 200


@pytest.mark.parametrize("first_operation", ["logout", "refresh"])
async def test_logout_and_refresh_serialize_on_the_same_token(
    client: AsyncClient,
    postgres_engine: AsyncEngine,
    existing_session: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
    first_operation: str,
) -> None:
    original = RefreshTokenRepository.find_by_hash_for_update
    locked = asyncio.Event()
    release = asyncio.Event()
    second_started = asyncio.Event()
    arrived = 0

    async def controlled_lock(
        self: RefreshTokenRepository, token_hash: str
    ) -> RefreshToken | None:
        nonlocal arrived
        arrived += 1
        position = arrived
        if position == 2:
            second_started.set()
        token = await original(self, token_hash)
        if position == 1:
            locked.set()
            await asyncio.wait_for(release.wait(), timeout=10)
        return token

    monkeypatch.setattr(
        RefreshTokenRepository, "find_by_hash_for_update", controlled_lock
    )
    headers = {"Cookie": f"refresh_token={existing_session.raw_token}"}
    second_operation = "refresh" if first_operation == "logout" else "logout"
    async with asyncio.TaskGroup() as tasks:
        first = tasks.create_task(
            client.post(f"/api/v1/auth/{first_operation}", headers=headers)
        )
        await asyncio.wait_for(locked.wait(), timeout=10)
        second = tasks.create_task(
            client.post(f"/api/v1/auth/{second_operation}", headers=headers)
        )
        await asyncio.wait_for(second_started.wait(), timeout=10)
        release.set()
    results = {first_operation: first.result(), second_operation: second.result()}
    assert results["logout"].status_code == 204
    assert results["refresh"].status_code == (
        401 if first_operation == "logout" else 200
    )
    async with create_session_factory(postgres_engine)() as session:
        tokens = (await session.scalars(select(RefreshToken))).all()
        old = next(token for token in tokens if token.id == existing_session.token_id)
        assert old.revoked_at is not None
        assert len(tokens) == (1 if first_operation == "logout" else 2)
        assert sum(token.revoked_at is None for token in tokens) == (
            0 if first_operation == "logout" else 1
        )
