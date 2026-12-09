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
from db.models.api_key import ApiKey
from db.session import create_session_factory
from db.uow import UnitOfWork
from utils.api_keys import generate_api_key, hash_api_key

pytestmark = [pytest.mark.anyio, pytest.mark.postgres]


@pytest.fixture
async def data(
    postgres_engine: AsyncEngine, registration_app: FastAPI
) -> SimpleNamespace:
    timestamp = datetime.now(UTC) - timedelta(days=1)
    raw_keys = [generate_api_key() for _ in range(5)]
    async with UnitOfWork(create_session_factory(postgres_engine)) as uow:
        owner = await uow.users.create(username="Alice", github_user_id=123)
        other = await uow.users.create(username="Bob", github_user_id=456)
        keys = []
        for index, raw in enumerate(raw_keys):
            key = await uow.api_keys.create(
                user_id=owner.id if index < 4 else other.id,
                name=f"Key {index}",
                key_hash=hash_api_key(raw),
            )
            key.created_at = timestamp - timedelta(days=1) if index == 0 else timestamp
            keys.append(key)
        await uow.api_keys.revoke(keys[3].id, user_id=owner.id, revoked_at=timestamp)
        await uow.commit()
        expected = [
            {
                "id": str(key.id),
                "name": key.name,
                "created_at": key.created_at.isoformat().replace("+00:00", "Z"),
            }
            for key in sorted(keys[:3], key=lambda key: (key.created_at, key.id))
        ]
        result = SimpleNamespace(
            owner=owner.id,
            other=other.id,
            expected=expected,
            raw_keys=raw_keys,
            revoked_id=keys[3].id,
        )
    result.access = await get_jwt_manager().create_access_token(result.owner)
    return result


@pytest.fixture
async def client(
    registration_app: FastAPI,
    postgres_engine: AsyncEngine,
    postgres_settings: DatabaseSettings,
    data: SimpleNamespace,
) -> AsyncIterator[AsyncClient]:
    registration_app.dependency_overrides[get_database_settings] = lambda: (
        postgres_settings.model_copy(update={"db": postgres_engine.url.database})
    )
    async with AsyncClient(
        transport=ASGITransport(app=registration_app, raise_app_exceptions=False),
        base_url="https://auth.example.test",
        headers={"Authorization": f"Bearer {data.access}"},
    ) as http_client:
        yield http_client


@pytest.mark.parametrize("other_user_query", [True, False])
async def test_list_is_sorted_contains_only_active_owned_keys_and_never_commits(
    client: AsyncClient,
    postgres_engine: AsyncEngine,
    data: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
    other_user_query: bool,
) -> None:
    async def forbidden_commit(_self: UnitOfWork) -> None:
        pytest.fail("Listing API keys must not commit")

    monkeypatch.setattr(UnitOfWork, "commit", forbidden_commit)
    params = {"user_id": str(data.other)} if other_user_query else {}
    response = await client.get("/api/v1/api-keys", params=params)
    assert response.status_code == 200, response.text
    assert response.json() == data.expected
    assert response.headers["cache-control"] == "no-store"
    assert "set-cookie" not in response.headers
    for raw in data.raw_keys:
        assert raw not in response.text and hash_api_key(raw) not in response.text
    async with create_session_factory(postgres_engine)() as session:
        keys = (await session.scalars(select(ApiKey))).all()
        assert len(keys) == 5
        assert {key.id for key in keys if key.revoked_at is not None} == {
            data.revoked_id
        }


@pytest.mark.parametrize("kind", ["no_keys", "only_revoked"])
async def test_no_active_owned_keys_returns_empty_list(
    client: AsyncClient, postgres_engine: AsyncEngine, data: SimpleNamespace, kind: str
) -> None:
    async with UnitOfWork(create_session_factory(postgres_engine)) as uow:
        if kind == "no_keys":
            owner = await uow.users.create(username="Charlie", github_user_id=789)
            user_id = owner.id
        else:
            user_id = data.owner
            for key in await uow.api_keys.get_active_by_user_id(user_id):
                await uow.api_keys.revoke(
                    key.id, user_id=user_id, revoked_at=datetime.now(UTC)
                )
        await uow.commit()
    access = await get_jwt_manager().create_access_token(user_id)
    response = await client.get(
        "/api/v1/api-keys", headers={"Authorization": f"Bearer {access}"}
    )
    assert response.status_code == 200 and response.json() == []


async def test_created_key_is_never_returned_by_repeated_listing(
    client: AsyncClient,
) -> None:
    created = await client.post("/api/v1/api-keys", json={"name": "New key"})
    assert created.status_code == 201
    new_key = created.json()
    expected = {name: new_key[name] for name in ("id", "name", "created_at")}
    for _ in range(2):
        response = await client.get("/api/v1/api-keys")
        assert response.status_code == 200
        assert expected in response.json()
        assert all(set(key) == {"id", "name", "created_at"} for key in response.json())
        assert new_key["key"] not in response.text
        assert hash_api_key(new_key["key"]) not in response.text
