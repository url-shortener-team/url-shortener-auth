from collections.abc import AsyncIterator
from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from httpx2 import ASGITransport, AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncEngine

from core.config import DatabaseSettings
from core.dependencies import get_database_settings, get_jwt_manager
from db.models.api_key import ApiKey
from db.models.user import User
from db.repositories.api_keys import ApiKeyRepository
from db.session import create_session_factory
from db.uow import UnitOfWork
from utils.api_keys import hash_api_key

pytestmark = [pytest.mark.anyio, pytest.mark.postgres]


@pytest.fixture
async def owner(
    postgres_engine: AsyncEngine, registration_app: FastAPI
) -> SimpleNamespace:
    async with UnitOfWork(create_session_factory(postgres_engine)) as uow:
        user = await uow.users.create(username="Alice", github_user_id=123)
        other = await uow.users.create(username="Bob", github_user_id=456)
        user_id, other_id = user.id, other.id
        await uow.commit()
    access = await get_jwt_manager().create_access_token(user_id)
    return SimpleNamespace(user_id=user_id, other_id=other_id, access=access)


@pytest.fixture
async def client(
    registration_app: FastAPI,
    postgres_engine: AsyncEngine,
    postgres_settings: DatabaseSettings,
    owner: SimpleNamespace,
) -> AsyncIterator[AsyncClient]:
    registration_app.dependency_overrides[get_database_settings] = lambda: (
        postgres_settings.model_copy(update={"db": postgres_engine.url.database})
    )
    async with AsyncClient(
        transport=ASGITransport(app=registration_app, raise_app_exceptions=False),
        base_url="https://auth.example.test",
        headers={"Authorization": f"Bearer {owner.access}"},
    ) as http_client:
        yield http_client


async def test_creation_persists_only_hash_for_jwt_owner(
    client: AsyncClient, postgres_engine: AsyncEngine, owner: SimpleNamespace
) -> None:
    before = datetime.now(UTC)
    response = await client.post("/api/v1/api-keys", json={"name": "  Рабочий ключ  "})
    after = datetime.now(UTC)
    assert response.status_code == 201, response.text
    data = response.json()
    assert set(data) == {"id", "name", "created_at", "key"}
    assert data["name"] == "Рабочий ключ" and data["key"].startswith("usk_")
    assert response.headers["cache-control"] == "no-store"
    assert "set-cookie" not in response.headers
    async with create_session_factory(postgres_engine)() as session:
        record = await session.get(ApiKey, UUID(data["id"]))
        assert record.user_id == owner.user_id and record.user_id != owner.other_id
        assert (
            record.key_hash == hash_api_key(data["key"])
            and record.key_hash != data["key"]
        )
        assert record.revoked_at is None and record.name == data["name"]
        assert before <= record.created_at <= after
        assert (
            record.created_at.isoformat().replace("+00:00", "Z") == data["created_at"]
        )
        assert record.key_hash not in response.text
        assert not hasattr(record, "key")


async def test_repeated_name_creates_distinct_keys(
    client: AsyncClient, postgres_engine: AsyncEngine
) -> None:
    first = await client.post("/api/v1/api-keys", json={"name": "CI"})
    second = await client.post("/api/v1/api-keys", json={"name": "CI"})
    assert first.status_code == second.status_code == 201
    assert first.json()["key"] != second.json()["key"]
    assert first.json()["id"] != second.json()["id"]
    async with create_session_factory(postgres_engine)() as session:
        assert await session.scalar(select(func.count()).select_from(ApiKey)) == 2


async def test_creation_cannot_override_owner(
    client: AsyncClient, postgres_engine: AsyncEngine, owner: SimpleNamespace
) -> None:
    response = await client.post(
        "/api/v1/api-keys", json={"name": "Work", "user_id": str(owner.other_id)}
    )
    assert response.status_code == 422
    async with create_session_factory(postgres_engine)() as session:
        assert await session.scalar(select(func.count()).select_from(ApiKey)) == 0


async def test_missing_user_cannot_create_key(
    client: AsyncClient, postgres_engine: AsyncEngine
) -> None:
    access = await get_jwt_manager().create_access_token(uuid4())
    response = await client.post(
        "/api/v1/api-keys",
        headers={"Authorization": f"Bearer {access}"},
        json={"name": "Work"},
    )
    assert response.status_code == 401
    async with create_session_factory(postgres_engine)() as session:
        assert await session.scalar(select(func.count()).select_from(ApiKey)) == 0


async def test_api_key_cannot_replace_jwt_for_key_management(
    client: AsyncClient, postgres_engine: AsyncEngine
) -> None:
    created = await client.post("/api/v1/api-keys", json={"name": "Work"})
    assert created.status_code == 201
    response = await client.post(
        "/api/v1/api-keys",
        headers={"Authorization": f"Bearer {created.json()['key']}"},
        json={"name": "Second key"},
    )
    assert response.status_code == 401
    async with create_session_factory(postgres_engine)() as session:
        assert await session.scalar(select(func.count()).select_from(ApiKey)) == 1


@pytest.mark.parametrize("failure", ["create", "commit"])
async def test_failure_rolls_back_and_returns_no_key(
    client: AsyncClient,
    postgres_engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
    failure: str,
) -> None:
    original_create = ApiKeyRepository.create

    async def failed_create(self: ApiKeyRepository, **values: object) -> None:
        await original_create(self, **values)
        raise RuntimeError("private-create-details")

    async def failed_commit(_self: UnitOfWork) -> None:
        raise RuntimeError("private-commit-details")

    if failure == "create":
        monkeypatch.setattr(ApiKeyRepository, "create", failed_create)
    else:
        monkeypatch.setattr(UnitOfWork, "commit", failed_commit)
    response = await client.post("/api/v1/api-keys", json={"name": "Work"})
    assert response.status_code == 500
    assert response.json()["code"] == "internal_error"
    assert "key" not in response.json() and "private-" not in response.text
    async with create_session_factory(postgres_engine)() as session:
        assert await session.scalar(select(func.count()).select_from(ApiKey)) == 0
        assert await session.scalar(select(func.count()).select_from(User)) == 2


async def test_hash_collision_does_not_leak_key_or_hash(
    client: AsyncClient,
    postgres_engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    first = await client.post("/api/v1/api-keys", json={"name": "First"})
    assert first.status_code == 201
    raw_key = first.json()["key"]
    monkeypatch.setattr("services.api_keys.generate_api_key", lambda: raw_key)
    failed = await client.post("/api/v1/api-keys", json={"name": "Second"})
    assert failed.status_code == 500
    for secret in (raw_key, hash_api_key(raw_key)):
        assert secret not in failed.text
        assert secret not in caplog.text
    async with create_session_factory(postgres_engine)() as session:
        assert await session.scalar(select(func.count()).select_from(ApiKey)) == 1
