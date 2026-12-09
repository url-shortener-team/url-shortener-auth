from collections.abc import AsyncIterator
from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from httpx2 import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine

from core.config import DatabaseSettings
from core.dependencies import get_database_settings, get_jwt_manager
from db.models.api_key import ApiKey
from db.repositories.api_keys import ApiKeyRepository
from db.session import create_session_factory
from db.uow import UnitOfWork
from utils.api_keys import generate_api_key, hash_api_key

pytestmark = [pytest.mark.anyio, pytest.mark.postgres]


@pytest.fixture
async def data(
    postgres_engine: AsyncEngine, registration_app: FastAPI
) -> SimpleNamespace:
    async with UnitOfWork(create_session_factory(postgres_engine)) as uow:
        owner = await uow.users.create(username="Alice", github_user_id=123)
        other = await uow.users.create(username="Bob", github_user_id=456)
        ids = []
        for user_id, name in [
            (owner.id, "Work"),
            (owner.id, "Spare"),
            (other.id, "Other"),
        ]:
            key = await uow.api_keys.create(
                user_id=user_id, name=name, key_hash=hash_api_key(generate_api_key())
            )
            ids.append(key.id)
        result = SimpleNamespace(
            owner=owner.id,
            other=other.id,
            key_id=ids[0],
            spare_id=ids[1],
            other_key_id=ids[2],
        )
        await uow.commit()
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


async def test_revocation_persists_and_repeat_keeps_original_time(
    client: AsyncClient, postgres_engine: AsyncEngine, data: SimpleNamespace
) -> None:
    before = datetime.now(UTC)
    response = await client.delete(f"/api/v1/api-keys/{data.key_id}")
    after = datetime.now(UTC)
    assert response.status_code == 204 and response.content == b""
    assert response.headers["cache-control"] == "no-store"
    assert "set-cookie" not in response.headers
    async with create_session_factory(postgres_engine)() as session:
        record = await session.get(ApiKey, data.key_id)
        revoked_at = record.revoked_at
        assert before <= revoked_at <= after
        assert record.user_id == data.owner
    listing = await client.get("/api/v1/api-keys")
    assert listing.status_code == 200
    assert {UUID(key["id"]) for key in listing.json()} == {data.spare_id}
    repeated = await client.delete(f"/api/v1/api-keys/{data.key_id}")
    assert repeated.status_code == 204
    async with create_session_factory(postgres_engine)() as session:
        keys = (await session.scalars(select(ApiKey))).all()
        assert len(keys) == 3
        assert (
            next(key for key in keys if key.id == data.key_id).revoked_at == revoked_at
        )
        assert all(key.revoked_at is None for key in keys if key.id != data.key_id)


@pytest.mark.parametrize("kind", ["unknown", "foreign"])
async def test_foreign_and_unknown_key_return_same_404_without_changes(
    client: AsyncClient, postgres_engine: AsyncEngine, data: SimpleNamespace, kind: str
) -> None:
    key_id = uuid4() if kind == "unknown" else data.other_key_id
    response = await client.delete(
        f"/api/v1/api-keys/{key_id}", params={"user_id": str(data.other)}
    )
    assert response.status_code == 404
    assert response.json() == {
        "code": "not_found",
        "message": "The requested resource was not found.",
    }
    async with create_session_factory(postgres_engine)() as session:
        keys = (await session.scalars(select(ApiKey))).all()
        assert len(keys) == 3 and all(key.revoked_at is None for key in keys)
    if kind == "foreign":
        owner_access = await get_jwt_manager().create_access_token(data.other)
        allowed = await client.delete(
            f"/api/v1/api-keys/{key_id}",
            headers={"Authorization": f"Bearer {owner_access}"},
        )
        assert allowed.status_code == 204


@pytest.mark.parametrize("failure", ["revoke", "commit"])
async def test_failed_revocation_rolls_back_and_can_be_retried(
    client: AsyncClient,
    postgres_engine: AsyncEngine,
    data: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
    failure: str,
) -> None:
    original = ApiKeyRepository.revoke

    async def failed_revoke(
        self: ApiKeyRepository, *args: object, **kwargs: object
    ) -> None:
        await original(self, *args, **kwargs)
        raise RuntimeError("private-revoke-details")

    async def failed_commit(_self: UnitOfWork) -> None:
        raise RuntimeError("private-commit-details")

    with monkeypatch.context() as faults:
        if failure == "revoke":
            faults.setattr(ApiKeyRepository, "revoke", failed_revoke)
        else:
            faults.setattr(UnitOfWork, "commit", failed_commit)
        response = await client.delete(f"/api/v1/api-keys/{data.key_id}")
    assert response.status_code == 500
    assert (
        response.json()["code"] == "internal_error" and "private-" not in response.text
    )
    async with create_session_factory(postgres_engine)() as session:
        keys = (await session.scalars(select(ApiKey))).all()
        assert len(keys) == 3 and all(key.revoked_at is None for key in keys)
    retried = await client.delete(f"/api/v1/api-keys/{data.key_id}")
    assert retried.status_code == 204
