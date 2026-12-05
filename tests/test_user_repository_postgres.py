import asyncio
from datetime import timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine

from core.exceptions import NotFoundError
from db.models.user import User
from db.session import create_session_factory
from db.uow import UnitOfWork

pytestmark = [pytest.mark.anyio, pytest.mark.postgres]


@pytest.mark.parametrize(
    ("password_hash", "github_user_id"),
    [("test-password-hash", None), (None, 123), ("test-password-hash", 123)],
)
async def test_create_returns_generated_fields_without_committing(
    postgres_engine: AsyncEngine, password_hash: str | None, github_user_id: int | None
) -> None:
    factory = create_session_factory(postgres_engine)
    async with UnitOfWork(factory) as uow:
        user = await uow.users.create(
            username="Alice", password_hash=password_hash, github_user_id=github_user_id
        )
        assert isinstance(user.id, UUID)
        assert user.created_at.utcoffset() == timedelta(0)
        assert user.username == "Alice"
        assert user.password_hash == password_hash
        assert user.github_user_id == github_user_id
        assert await uow.users.get_by_id(user.id) is user
        async with factory() as independent_session:
            assert await independent_session.get(User, user.id) is None
        await uow.commit()
        user_id = user.id
    async with UnitOfWork(factory) as uow:
        assert (await uow.users.get_by_id(user_id)).username == "Alice"


@pytest.mark.parametrize(
    ("field", "lookup"),
    [
        ("id", None),
        ("username", "alice"),
        ("username", "ALICE"),
        ("username", "aLiCe"),
        ("github_user_id", 123),
    ],
)
async def test_get_and_find_return_user_by_supported_identifiers(
    postgres_engine: AsyncEngine, field: str, lookup: str | int | None
) -> None:
    factory = create_session_factory(postgres_engine)
    async with UnitOfWork(factory) as uow:
        user = await uow.users.create(username="Alice", github_user_id=123)
        user_id = user.id
        await uow.commit()
    if field == "id":
        lookup = user_id
    async with UnitOfWork(factory) as uow:
        found = await getattr(uow.users, f"find_by_{field}")(lookup)
        required = await getattr(uow.users, f"get_by_{field}")(lookup)
        assert found is not None
        assert found.id == required.id == user_id
        assert found.username == "Alice"


@pytest.mark.parametrize(
    ("field", "lookup"),
    [("id", uuid4()), ("username", "Missing"), ("github_user_id", 999)],
)
async def test_missing_user_is_optional_for_find_and_required_for_get(
    postgres_engine: AsyncEngine, field: str, lookup: UUID | str | int
) -> None:
    async with UnitOfWork(create_session_factory(postgres_engine)) as uow:
        assert await getattr(uow.users, f"find_by_{field}")(lookup) is None
        with pytest.raises(NotFoundError):
            await getattr(uow.users, f"get_by_{field}")(lookup)


async def test_username_search_treats_wildcards_as_literal_characters(
    postgres_engine: AsyncEngine,
) -> None:
    async with UnitOfWork(create_session_factory(postgres_engine)) as uow:
        literal = await uow.users.create(username="User_%", github_user_id=123)
        await uow.users.create(username="User_ab", github_user_id=456)
        assert (await uow.users.get_by_username("user_%")).id == literal.id
        assert await uow.users.find_by_username("user__") is None


async def test_exit_without_commit_rolls_back_repository_create(
    postgres_engine: AsyncEngine,
) -> None:
    factory = create_session_factory(postgres_engine)
    async with UnitOfWork(factory) as uow:
        user_id = (await uow.users.create(username="Alice", github_user_id=123)).id
    async with UnitOfWork(factory) as uow:
        assert await uow.users.find_by_id(user_id) is None


@pytest.mark.parametrize(("username", "github_user_id"), [("alice", 456), ("Bob", 123)])
async def test_duplicate_identity_rolls_back_all_repository_changes(
    postgres_engine: AsyncEngine, username: str, github_user_id: int
) -> None:
    factory = create_session_factory(postgres_engine)
    with pytest.raises(IntegrityError):
        async with UnitOfWork(factory) as uow:
            await uow.users.create(username="Alice", github_user_id=123)
            await uow.users.create(username=username, github_user_id=github_user_id)
    async with UnitOfWork(factory) as uow:
        assert await uow.users.find_by_username("Alice") is None
        assert await uow.users.find_by_github_user_id(123) is None


async def test_repository_uses_current_transaction_after_rollback(
    postgres_engine: AsyncEngine,
) -> None:
    factory = create_session_factory(postgres_engine)
    async with UnitOfWork(factory) as uow:
        repository = uow.users
        discarded_id = (
            await repository.create(username="Discarded", github_user_id=123)
        ).id
        await uow.rollback()
        assert uow.users is repository
        assert await repository.find_by_id(discarded_id) is None
        kept_id = (await repository.create(username="Kept", github_user_id=123)).id
        await uow.commit()
    async with UnitOfWork(factory) as uow:
        assert await uow.users.find_by_id(discarded_id) is None
        assert (await uow.users.get_by_id(kept_id)).username == "Kept"


async def test_retained_repository_rejects_cached_user_after_uow_exit(
    postgres_engine: AsyncEngine,
) -> None:
    async with UnitOfWork(create_session_factory(postgres_engine)) as uow:
        repository = uow.users
        user = await repository.create(username="Alice", github_user_id=123)
        await uow.commit()
        assert await repository.get_by_id(user.id) is user
        user_id = user.id
    with pytest.raises(RuntimeError, match="only available inside"):
        await repository.get_by_id(user_id)


async def test_concurrent_registration_has_one_owner(
    postgres_engine: AsyncEngine,
) -> None:
    factory = create_session_factory(postgres_engine)

    async def register(username: str) -> UUID | None:
        try:
            async with UnitOfWork(factory) as uow:
                user = await uow.users.create(
                    username=username, password_hash="test-password-hash"
                )
                await uow.commit()
                return user.id
        except IntegrityError:
            return None

    results = await asyncio.gather(register("Alice"), register("alice"))
    winners = [user_id for user_id in results if user_id is not None]
    assert len(winners) == 1
    async with UnitOfWork(factory) as uow:
        assert (await uow.users.get_by_username("ALICE")).id == winners[0]
    assert postgres_engine.sync_engine.pool.checkedout() == 0
