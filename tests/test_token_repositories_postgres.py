import asyncio
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine

from core.exceptions import NotFoundError
from db.models.api_key import ApiKey
from db.models.refresh_token import RefreshToken
from db.session import create_session_factory
from db.uow import UnitOfWork

pytestmark = [pytest.mark.anyio, pytest.mark.postgres]


async def create_record(
    uow: UnitOfWork,
    repository_name: str,
    user_id: UUID,
    digest: str,
    expires_at: datetime | None = None,
) -> ApiKey | RefreshToken:
    if repository_name == "api_keys":
        return await uow.api_keys.create(
            user_id=user_id, name="Test key", key_hash=digest
        )
    return await uow.refresh_tokens.create(
        user_id=user_id,
        token_hash=digest,
        expires_at=expires_at or datetime.now(UTC) + timedelta(days=7),
    )


async def revoke_record(
    uow: UnitOfWork,
    repository_name: str,
    record_id: UUID,
    user_id: UUID,
    revoked_at: datetime,
) -> ApiKey | RefreshToken:
    if repository_name == "api_keys":
        return await uow.api_keys.revoke(
            record_id, user_id=user_id, revoked_at=revoked_at
        )
    return await uow.refresh_tokens.revoke(record_id, revoked_at=revoked_at)


@pytest.mark.parametrize("repository_name", ["api_keys", "refresh_tokens"])
async def test_create_lookup_and_commit_share_users_transaction(
    postgres_engine: AsyncEngine, repository_name: str
) -> None:
    factory = create_session_factory(postgres_engine)
    async with UnitOfWork(factory) as uow:
        owner = await uow.users.create(username="Alice", github_user_id=123)
        repository = getattr(uow, repository_name)
        record = await create_record(
            uow, repository_name, owner.id, "Case-Sensitive-Hash"
        )
        assert isinstance(record.id, UUID)
        assert record.created_at.utcoffset() == timedelta(0)
        assert record.revoked_at is None
        assert await repository.get_by_id(record.id) is record
        assert await repository.find_by_id(record.id) is record
        assert await repository.get_by_hash("Case-Sensitive-Hash") is record
        assert await repository.find_by_hash("case-sensitive-hash") is None
        record_id, user_id = record.id, owner.id
        async with UnitOfWork(factory) as independent:
            assert (
                await getattr(independent, repository_name).find_by_id(record_id)
                is None
            )
        await uow.commit()
    async with UnitOfWork(factory) as uow:
        stored = await getattr(uow, repository_name).get_by_hash("Case-Sensitive-Hash")
        assert stored.id == record_id
        assert stored.user_id == user_id
        assert (await uow.users.get_by_id(user_id)).username == "Alice"


@pytest.mark.parametrize("repository_name", ["api_keys", "refresh_tokens"])
async def test_missing_token_find_returns_none_and_get_or_revoke_raises(
    postgres_engine: AsyncEngine, repository_name: str
) -> None:
    async with UnitOfWork(create_session_factory(postgres_engine)) as uow:
        repository = getattr(uow, repository_name)
        assert await repository.find_by_id(uuid4()) is None
        assert await repository.find_by_hash("missing-hash") is None
        with pytest.raises(NotFoundError):
            await repository.get_by_id(uuid4())
        with pytest.raises(NotFoundError):
            await repository.get_by_hash("missing-hash")
        with pytest.raises(NotFoundError):
            await revoke_record(
                uow, repository_name, uuid4(), uuid4(), datetime.now(UTC)
            )


async def test_exit_without_commit_rolls_back_all_three_repositories(
    postgres_engine: AsyncEngine,
) -> None:
    factory = create_session_factory(postgres_engine)
    async with UnitOfWork(factory) as uow:
        owner = await uow.users.create(username="Alice", github_user_id=123)
        key = await uow.api_keys.create(
            user_id=owner.id, name="Key", key_hash="key-hash"
        )
        token = await uow.refresh_tokens.create(
            user_id=owner.id,
            token_hash="token-hash",
            expires_at=datetime.now(UTC) + timedelta(days=7),
        )
        user_id, key_id, token_id = owner.id, key.id, token.id
    async with UnitOfWork(factory) as uow:
        assert await uow.users.find_by_id(user_id) is None
        assert await uow.api_keys.find_by_id(key_id) is None
        assert await uow.refresh_tokens.find_by_id(token_id) is None


@pytest.mark.parametrize("repository_name", ["api_keys", "refresh_tokens"])
async def test_duplicate_hash_rolls_back_owner_and_records(
    postgres_engine: AsyncEngine, repository_name: str
) -> None:
    factory = create_session_factory(postgres_engine)
    with pytest.raises(IntegrityError):
        async with UnitOfWork(factory) as uow:
            owner = await uow.users.create(username="Alice", github_user_id=123)
            await create_record(uow, repository_name, owner.id, "duplicate-hash")
            await create_record(uow, repository_name, owner.id, "duplicate-hash")
    async with UnitOfWork(factory) as uow:
        assert await uow.users.find_by_username("Alice") is None
        assert (
            await getattr(uow, repository_name).find_by_hash("duplicate-hash") is None
        )


@pytest.mark.parametrize("repository_name", ["api_keys", "refresh_tokens"])
async def test_token_owner_must_exist(
    postgres_engine: AsyncEngine, repository_name: str
) -> None:
    with pytest.raises(IntegrityError):
        async with UnitOfWork(create_session_factory(postgres_engine)) as uow:
            await create_record(uow, repository_name, uuid4(), "orphan-hash")


@pytest.mark.parametrize("repository_name", ["api_keys", "refresh_tokens"])
async def test_revoke_preserves_first_timestamp_and_updates_loaded_record(
    postgres_engine: AsyncEngine, repository_name: str
) -> None:
    factory = create_session_factory(postgres_engine)
    revoked_at = datetime.now(UTC)
    async with UnitOfWork(factory) as uow:
        owner = await uow.users.create(username="Alice", github_user_id=123)
        record = await create_record(uow, repository_name, owner.id, "test-hash")
        record_id, user_id = record.id, owner.id
        await uow.commit()
    async with UnitOfWork(factory) as uow:
        repository = getattr(uow, repository_name)
        loaded = await repository.get_by_id(record_id)
        revoked = await revoke_record(
            uow, repository_name, record_id, user_id, revoked_at
        )
        assert revoked is loaded
        assert loaded.revoked_at == revoked_at
        repeated = await revoke_record(
            uow, repository_name, record_id, user_id, revoked_at + timedelta(hours=1)
        )
        assert repeated.revoked_at == revoked_at
        assert (await repository.get_by_hash("test-hash")).id == record_id
        await uow.commit()
    async with UnitOfWork(factory) as uow:
        assert (
            await getattr(uow, repository_name).get_by_id(record_id)
        ).revoked_at == revoked_at


@pytest.mark.parametrize("repository_name", ["api_keys", "refresh_tokens"])
async def test_revoke_without_commit_is_rolled_back(
    postgres_engine: AsyncEngine, repository_name: str
) -> None:
    factory = create_session_factory(postgres_engine)
    async with UnitOfWork(factory) as uow:
        owner = await uow.users.create(username="Alice", github_user_id=123)
        record = await create_record(uow, repository_name, owner.id, "test-hash")
        record_id, user_id = record.id, owner.id
        await uow.commit()
    async with UnitOfWork(factory) as uow:
        await revoke_record(uow, repository_name, record_id, user_id, datetime.now(UTC))
    async with UnitOfWork(factory) as uow:
        assert (
            await getattr(uow, repository_name).get_by_id(record_id)
        ).revoked_at is None


async def test_api_key_list_contains_only_owners_active_keys(
    postgres_engine: AsyncEngine,
) -> None:
    async with UnitOfWork(create_session_factory(postgres_engine)) as uow:
        owner = await uow.users.create(username="Alice", github_user_id=123)
        other = await uow.users.create(username="Bob", github_user_id=456)
        first = await uow.api_keys.create(
            user_id=owner.id, name="First", key_hash="first"
        )
        second = await uow.api_keys.create(
            user_id=owner.id, name="Second", key_hash="second"
        )
        revoked = await uow.api_keys.create(
            user_id=owner.id, name="Revoked", key_hash="revoked"
        )
        await uow.api_keys.create(user_id=other.id, name="Other", key_hash="other")
        await uow.api_keys.revoke(
            revoked.id, user_id=owner.id, revoked_at=datetime.now(UTC)
        )
        records = await uow.api_keys.get_active_by_user_id(owner.id)
        assert {record.id for record in records} == {first.id, second.id}
        assert [(record.created_at, record.id) for record in records] == sorted(
            (record.created_at, record.id) for record in records
        )
        assert await uow.api_keys.get_active_by_user_id(uuid4()) == []


async def test_cannot_revoke_another_owners_api_key(
    postgres_engine: AsyncEngine,
) -> None:
    async with UnitOfWork(create_session_factory(postgres_engine)) as uow:
        owner = await uow.users.create(username="Alice", github_user_id=123)
        other = await uow.users.create(username="Bob", github_user_id=456)
        key = await uow.api_keys.create(
            user_id=owner.id, name="Key", key_hash="key-hash"
        )
        with pytest.raises(NotFoundError):
            await uow.api_keys.revoke(
                key.id, user_id=other.id, revoked_at=datetime.now(UTC)
            )
        assert (await uow.api_keys.get_by_id(key.id)).revoked_at is None
        assert len(await uow.api_keys.get_active_by_user_id(owner.id)) == 1


async def test_refresh_expiry_is_stored_without_filtering_or_deleting_record(
    postgres_engine: AsyncEngine,
) -> None:
    factory = create_session_factory(postgres_engine)
    expires_at = datetime.now(UTC) - timedelta(days=1)
    async with UnitOfWork(factory) as uow:
        owner = await uow.users.create(username="Alice", github_user_id=123)
        token = await uow.refresh_tokens.create(
            user_id=owner.id, token_hash="expired-hash", expires_at=expires_at
        )
        token_id = token.id
        assert token.expires_at == expires_at
        await uow.commit()
    async with UnitOfWork(factory) as uow:
        stored = await uow.refresh_tokens.get_by_hash("expired-hash")
        assert stored.id == token_id
        assert stored.expires_at == expires_at
        assert stored.revoked_at is None


@pytest.mark.parametrize("repository_name", ["api_keys", "refresh_tokens"])
async def test_repositories_remain_available_after_explicit_rollback(
    postgres_engine: AsyncEngine, repository_name: str
) -> None:
    async with UnitOfWork(create_session_factory(postgres_engine)) as uow:
        owner = await uow.users.create(username="Alice", github_user_id=123)
        owner_id = owner.id
        await uow.commit()
        repository = getattr(uow, repository_name)
        record_id = (
            await create_record(uow, repository_name, owner_id, "test-hash")
        ).id
        await uow.rollback()
        assert getattr(uow, repository_name) is repository
        assert await repository.find_by_id(record_id) is None
        assert (
            await create_record(uow, repository_name, owner_id, "test-hash")
        ).id != record_id
        await uow.commit()


@pytest.mark.parametrize("repository_name", ["api_keys", "refresh_tokens"])
async def test_concurrent_revoke_keeps_the_first_committed_timestamp(
    postgres_engine: AsyncEngine, repository_name: str
) -> None:
    factory = create_session_factory(postgres_engine)
    async with UnitOfWork(factory) as uow:
        owner = await uow.users.create(username="Alice", github_user_id=123)
        record = await create_record(uow, repository_name, owner.id, "test-hash")
        record_id, user_id = record.id, owner.id
        await uow.commit()
    timestamp = datetime.now(UTC)

    async def revoke(value: datetime) -> datetime:
        async with UnitOfWork(factory) as uow:
            record = await revoke_record(
                uow, repository_name, record_id, user_id, value
            )
            assert record.revoked_at is not None
            recorded_timestamp = record.revoked_at
            await uow.commit()
            return recorded_timestamp

    timestamps = await asyncio.gather(
        revoke(timestamp), revoke(timestamp + timedelta(seconds=1))
    )
    assert timestamps[0] == timestamps[1]
    assert timestamps[0] in {timestamp, timestamp + timedelta(seconds=1)}
    async with UnitOfWork(factory) as uow:
        assert (
            await getattr(uow, repository_name).get_by_id(record_id)
        ).revoked_at == timestamps[0]
    assert postgres_engine.sync_engine.pool.checkedout() == 0
