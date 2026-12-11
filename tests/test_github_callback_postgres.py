from collections.abc import AsyncIterator
from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse

import pytest
from fastapi import FastAPI
from httpx2 import ASGITransport, AsyncClient, MockTransport, Response
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncEngine

from core.config import DatabaseSettings
from core.dependencies import (
    get_database_settings,
    get_github_oauth,
    get_github_settings,
    get_jwt_manager,
)
from db.models.refresh_token import RefreshToken
from db.models.user import User
from db.session import create_session_factory
from utils.tokens import hash_refresh_token

pytestmark = [pytest.mark.anyio, pytest.mark.postgres]
LOGIN = "/api/v1/auth/github/login"
CALLBACK = "/api/v1/auth/github/callback"


@pytest.fixture
def provider() -> SimpleNamespace:
    return SimpleNamespace(github_id=123, github_login="Alice", unavailable=False)


@pytest.fixture
async def client(
    registration_app: FastAPI,
    postgres_engine: AsyncEngine,
    postgres_settings: DatabaseSettings,
    provider: SimpleNamespace,
) -> AsyncIterator[AsyncClient]:
    registration_app.dependency_overrides[get_database_settings] = lambda: (
        postgres_settings.model_copy(update={"db": postgres_engine.url.database})
    )

    def github():
        remote = get_github_oauth(get_github_settings())
        remote.client_kwargs["transport"] = MockTransport(
            lambda request: (
                Response(503, json={"message": "example-provider-failure"})
                if provider.unavailable
                else Response(
                    200,
                    json={
                        "access_token": "example-provider-token",
                        "token_type": "bearer",
                    },
                )
                if request.method == "POST"
                else Response(
                    200, json={"id": provider.github_id, "login": provider.github_login}
                )
            )
        )
        return remote

    registration_app.dependency_overrides[get_github_oauth] = github
    async with AsyncClient(
        transport=ASGITransport(app=registration_app, raise_app_exceptions=False),
        base_url="https://auth.example.test",
        headers={"Origin": "https://app.example.test", "X-CSRF-Protection": "1"},
        follow_redirects=False,
    ) as http_client:
        yield http_client


async def complete_login(client: AsyncClient, code: str) -> Response:
    started = await client.get(LOGIN)
    assert started.status_code == 302
    state = parse_qs(urlparse(started.headers["location"]).query)["state"][0]
    return await client.get(CALLBACK, params={"state": state, "code": code})


async def test_github_callback_refresh_and_me_use_same_local_user(
    client: AsyncClient, postgres_engine: AsyncEngine
) -> None:
    response = await complete_login(client, "first-code")
    assert response.status_code == 303
    assert response.headers["location"] == str(
        get_github_settings().frontend_redirect_uri
    )
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["referrer-policy"] == "no-referrer"
    refresh = client.cookies.get("refresh_token")
    assert refresh and refresh not in response.text + response.headers["location"]
    assert client.cookies.get(get_github_settings().cookie_name) is None
    async with create_session_factory(postgres_engine)() as session:
        user = (await session.scalars(select(User))).one()
        token = (await session.scalars(select(RefreshToken))).one()
        assert user.username == "github:123" and user.password_hash is None
        assert user.github_user_id == 123 and token.user_id == user.id
        user_id = user.id
        assert token.token_hash == hash_refresh_token(refresh)
    renewed = await client.post("/api/v1/auth/refresh")
    assert renewed.status_code == 200
    claims = await get_jwt_manager().decode_access_token(renewed.json()["access_token"])
    assert claims.sub == user_id
    assert client.cookies.get("refresh_token") != refresh
    me = await client.get(
        "/api/v1/auth/me",
        headers={"Authorization": f"Bearer {renewed.json()['access_token']}"},
    )
    assert me.status_code == 200
    assert me.json()["id"] == str(user_id)
    assert me.json()["username"] == "github:123"
    async with create_session_factory(postgres_engine)() as session:
        old_token = await session.scalar(
            select(RefreshToken).where(
                RefreshToken.token_hash == hash_refresh_token(refresh)
            )
        )
        assert old_token.revoked_at is not None
    assert (await client.post("/api/v1/auth/logout")).status_code == 204


async def test_repeated_callback_creates_session_for_same_github_id(
    client: AsyncClient, postgres_engine: AsyncEngine, provider: SimpleNamespace
) -> None:
    assert (await complete_login(client, "first-code")).status_code == 303
    first_refresh = client.cookies.get("refresh_token")
    provider.github_login = "Renamed"
    assert (await complete_login(client, "second-code")).status_code == 303
    assert client.cookies.get("refresh_token") != first_refresh
    async with create_session_factory(postgres_engine)() as session:
        user = (await session.scalars(select(User))).one()
        tokens = (await session.scalars(select(RefreshToken))).all()
        assert user.username == "github:123"
        assert len(tokens) == 2 and all(token.user_id == user.id for token in tokens)


@pytest.mark.parametrize(
    "reason", ["access_denied", "invalid_state", "provider_unavailable"]
)
async def test_failed_new_login_preserves_existing_session(
    client: AsyncClient,
    postgres_engine: AsyncEngine,
    provider: SimpleNamespace,
    reason: str,
) -> None:
    assert (await complete_login(client, "first-code")).status_code == 303
    original_refresh = client.cookies.get("refresh_token")
    provider.github_id, provider.github_login = 456, "Bob"
    started = await client.get(LOGIN)
    state = parse_qs(urlparse(started.headers["location"]).query)["state"][0]
    params = {"state": state, "code": "second-code"}
    if reason == "access_denied":
        params = {"state": state, "error": "access_denied"}
    elif reason == "invalid_state":
        params["state"] = "wrong-state"
    else:
        provider.unavailable = True
    response = await client.get(CALLBACK, params=params)
    assert response.status_code == 303
    assert response.headers["location"] == (
        f"{get_github_settings().frontend_redirect_uri}?oauth_error={reason}"
    )
    assert "refresh_token" not in response.headers.get("set-cookie", "")
    assert client.cookies.get("refresh_token") == original_refresh
    async with create_session_factory(postgres_engine)() as session:
        assert await session.scalar(select(func.count()).select_from(User)) == 1
        token = (await session.scalars(select(RefreshToken))).one()
        assert token.revoked_at is None
        assert token.token_hash == hash_refresh_token(original_refresh)
    assert (await client.post("/api/v1/auth/refresh")).status_code == 200


async def test_callback_database_failure_rolls_back_new_account_and_preserves_old_session(
    client: AsyncClient,
    postgres_engine: AsyncEngine,
    provider: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert (await complete_login(client, "first-code")).status_code == 303
    old_refresh = client.cookies.get("refresh_token")
    provider.github_id, provider.github_login = 456, "Bob"
    monkeypatch.setattr("services.auth.generate_refresh_token", lambda: old_refresh)
    response = await complete_login(client, "second-code")
    assert response.status_code == 500
    assert response.json()["code"] == "internal_error"
    assert "refresh_token" not in response.headers.get("set-cookie", "")
    assert client.cookies.get("refresh_token") == old_refresh
    async with create_session_factory(postgres_engine)() as session:
        assert await session.scalar(select(func.count()).select_from(User)) == 1
        assert await session.scalar(select(func.count()).select_from(RefreshToken)) == 1
        assert (
            await session.scalar(select(User).where(User.github_user_id == 456)) is None
        )
