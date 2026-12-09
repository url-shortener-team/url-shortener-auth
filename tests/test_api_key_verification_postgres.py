from collections.abc import AsyncIterator
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from httpx2 import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine

from core.config import DatabaseSettings, InternalServiceSettings
from core.dependencies import get_database_settings, get_jwt_manager
from db.models.api_key import ApiKey
from db.repositories.api_keys import ApiKeyRepository
from db.session import create_session_factory
from db.uow import UnitOfWork
from utils.api_keys import generate_api_key, hash_api_key

pytestmark = [pytest.mark.anyio, pytest.mark.postgres]


@pytest.fixture
async def data(postgres_engine: AsyncEngine, internal_app: FastAPI) -> SimpleNamespace:
    raw = [generate_api_key() for _ in range(3)]
    async with UnitOfWork(create_session_factory(postgres_engine)) as uow:
        alice = await uow.users.create(username="Alice", github_user_id=123)
        bob = await uow.users.create(username="Bob", github_user_id=456)
        keys = []
        for owner, token in [(alice.id, raw[0]), (bob.id, raw[1]), (alice.id, raw[2])]:
            keys.append(
                await uow.api_keys.create(
                    user_id=owner, name="Work", key_hash=hash_api_key(token)
                )
            )
        await uow.api_keys.revoke(
            keys[2].id, user_id=alice.id, revoked_at=datetime.now(UTC)
        )
        await uow.commit()
        return SimpleNamespace(
            alice=alice.id,
            bob=bob.id,
            raw=raw,
            active_id=keys[0].id,
            revoked_id=keys[2].id,
        )


@pytest.fixture
async def client(
    internal_app: FastAPI,
    postgres_engine: AsyncEngine,
    postgres_settings: DatabaseSettings,
    internal_service_settings: InternalServiceSettings,
) -> AsyncIterator[AsyncClient]:
    internal_app.dependency_overrides[get_database_settings] = lambda: (
        postgres_settings.model_copy(update={"db": postgres_engine.url.database})
    )
    async with AsyncClient(
        transport=ASGITransport(app=internal_app, raise_app_exceptions=False),
        base_url="https://auth.example.test",
        headers={
            "Authorization": f"Bearer {internal_service_settings.service_token.get_secret_value()}"
        },
    ) as http_client:
        yield http_client


@pytest.mark.parametrize("index", [0, 1])
async def test_verification_returns_actual_owner_without_jwt_or_commit(
    client: AsyncClient,
    internal_app: FastAPI,
    postgres_engine: AsyncEngine,
    data: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
    index: int,
) -> None:
    def forbidden_jwt() -> None:
        pytest.fail("Internal verification must not use a user JWT")

    async def forbidden_commit(_self: UnitOfWork) -> None:
        pytest.fail("Verification must not commit")

    internal_app.dependency_overrides[get_jwt_manager] = forbidden_jwt
    monkeypatch.setattr(UnitOfWork, "commit", forbidden_commit)
    owner = data.alice if index == 0 else data.bob
    response = await client.post(
        "/internal/api-keys/verify", json={"api_key": data.raw[index]}
    )
    assert response.status_code == 200, response.text
    assert response.json() == {"user_id": str(owner)}
    assert response.headers["cache-control"] == "no-store"
    assert "set-cookie" not in response.headers
    assert data.raw[index] not in response.text
    assert hash_api_key(data.raw[index]) not in response.text
    async with create_session_factory(postgres_engine)() as session:
        keys = (await session.scalars(select(ApiKey))).all()
        assert len(keys) == 3
        assert {key.id for key in keys if key.revoked_at is not None} == {
            data.revoked_id
        }


@pytest.mark.parametrize("state", ["unknown", "revoked", "changed", "malformed"])
async def test_invalid_keys_have_same_safe_401(
    client: AsyncClient, data: SimpleNamespace, state: str
) -> None:
    raw = {
        "unknown": generate_api_key(),
        "revoked": data.raw[2],
        "changed": data.raw[0][:-1] + ("A" if data.raw[0][-1] != "A" else "B"),
        "malformed": "invalid-api-key",
    }[state]
    response = await client.post("/internal/api-keys/verify", json={"api_key": raw})
    assert response.status_code == 401
    assert response.json() == {
        "code": "unauthorized",
        "message": "Authentication is required.",
    }
    assert response.headers["www-authenticate"] == "Bearer"
    assert raw not in response.text and "set-cookie" not in response.headers


async def test_user_jwt_does_not_authorize_internal_request(
    client: AsyncClient, internal_app: FastAPI, data: SimpleNamespace
) -> None:
    access = await get_jwt_manager().create_access_token(data.alice)

    def forbidden_database() -> None:
        pytest.fail("User JWT must not authorize internal database access")

    internal_app.dependency_overrides[get_database_settings] = forbidden_database
    response = await client.post(
        "/internal/api-keys/verify",
        headers={"Authorization": f"Bearer {access}"},
        json={"api_key": data.raw[0]},
    )
    assert response.status_code == 401


async def test_revocation_is_seen_by_next_verification(
    client: AsyncClient, data: SimpleNamespace
) -> None:
    initial = await client.post(
        "/internal/api-keys/verify", json={"api_key": data.raw[0]}
    )
    assert initial.status_code == 200
    access = await get_jwt_manager().create_access_token(data.alice)
    revoked = await client.delete(
        f"/api/v1/api-keys/{data.active_id}",
        headers={"Authorization": f"Bearer {access}"},
    )
    assert revoked.status_code == 204
    rejected = await client.post(
        "/internal/api-keys/verify", json={"api_key": data.raw[0]}
    )
    assert rejected.status_code == 401
    other = await client.post(
        "/internal/api-keys/verify", json={"api_key": data.raw[1]}
    )
    assert other.status_code == 200 and other.json() == {"user_id": str(data.bob)}


async def test_database_failure_does_not_leak_keys_or_service_credentials(
    client: AsyncClient,
    data: SimpleNamespace,
    internal_service_settings: InternalServiceSettings,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    secrets = [
        data.raw[0],
        hash_api_key(data.raw[0]),
        internal_service_settings.service_token.get_secret_value(),
    ]

    async def fail(*_args: object, **_kwargs: object) -> None:
        raise SQLAlchemyError("private-details: " + " ".join(secrets))

    monkeypatch.setattr(ApiKeyRepository, "find_by_hash", fail)
    response = await client.post(
        "/internal/api-keys/verify", json={"api_key": data.raw[0]}
    )
    assert response.status_code == 500
    assert response.json()["code"] == "internal_error"
    for secret in secrets:
        assert secret not in response.text and secret not in caplog.text
