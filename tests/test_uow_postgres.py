import asyncio

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError, InvalidRequestError
from sqlalchemy.ext.asyncio import AsyncEngine

from db.models.user import User
from db.session import create_session_factory
from db.uow import UnitOfWork

pytestmark = [pytest.mark.anyio, pytest.mark.postgres]


async def test_explicit_commit_persists_changes(postgres_engine: AsyncEngine) -> None:
    factory = create_session_factory(postgres_engine)
    async with UnitOfWork(factory) as uow:
        user = User(username="Alice", password_hash="test-password-hash")
        uow._get_session().add(user)
        await uow.commit()
        user_id = user.id
    async with factory() as session:
        stored = await session.get(User, user_id)
        assert stored is not None
        assert stored.username == "Alice"


@pytest.mark.parametrize("flush_before_exit", [False, True])
async def test_exit_without_commit_discards_changes(
    postgres_engine: AsyncEngine, flush_before_exit: bool
) -> None:
    factory = create_session_factory(postgres_engine)
    async with UnitOfWork(factory) as uow:
        session = uow._get_session()
        session.add(User(username="Alice", password_hash="test-password-hash"))
        if flush_before_exit:
            await session.flush()
    assert postgres_engine.sync_engine.pool.checkedout() == 0
    async with factory() as session:
        assert (await session.scalars(select(User))).all() == []


async def test_body_exception_rolls_back_and_propagates(
    postgres_engine: AsyncEngine,
) -> None:
    factory = create_session_factory(postgres_engine)
    failure = RuntimeError("Business operation failed")
    with pytest.raises(RuntimeError, match="Business operation failed") as caught:
        async with UnitOfWork(factory) as uow:
            session = uow._get_session()
            session.add(User(username="Alice", password_hash="test-password-hash"))
            await session.flush()
            raise failure
    assert caught.value is failure
    assert postgres_engine.sync_engine.pool.checkedout() == 0
    async with factory() as session:
        assert (await session.scalars(select(User))).all() == []


async def test_failed_commit_leaves_no_partial_changes(
    postgres_engine: AsyncEngine,
) -> None:
    factory = create_session_factory(postgres_engine)
    with pytest.raises(IntegrityError):
        async with UnitOfWork(factory) as uow:
            session = uow._get_session()
            session.add(User(username="Alice", password_hash="test-password-hash"))
            await session.flush()
            session.add(User(username="alice", password_hash="another-hash"))
            await uow.commit()
    assert postgres_engine.sync_engine.pool.checkedout() == 0
    async with factory() as session:
        assert (await session.scalars(select(User))).all() == []


async def test_explicit_rollback_allows_a_new_transaction(
    postgres_engine: AsyncEngine,
) -> None:
    factory = create_session_factory(postgres_engine)
    async with UnitOfWork(factory) as uow:
        session = uow._get_session()
        session.add(User(username="Discarded", password_hash="test-password-hash"))
        await session.flush()
        await uow.rollback()
        session.add(User(username="Kept", password_hash="test-password-hash"))
        await uow.commit()
    async with factory() as session:
        assert (await session.scalars(select(User.username))).all() == ["Kept"]


async def test_exception_after_commit_only_rolls_back_later_changes(
    postgres_engine: AsyncEngine,
) -> None:
    factory = create_session_factory(postgres_engine)
    with pytest.raises(RuntimeError, match="Failure after commit"):
        async with UnitOfWork(factory) as uow:
            session = uow._get_session()
            session.add(User(username="Committed", password_hash="test-password-hash"))
            await uow.commit()
            session.add(User(username="Discarded", password_hash="test-password-hash"))
            await session.flush()
            raise RuntimeError("Failure after commit")
    async with factory() as session:
        assert (await session.scalars(select(User.username))).all() == ["Committed"]


async def test_closed_session_cannot_start_another_transaction(
    postgres_engine: AsyncEngine,
) -> None:
    factory = create_session_factory(postgres_engine)
    async with UnitOfWork(factory) as uow:
        session = uow._get_session()
        assert await session.scalar(text("SELECT 1")) == 1
    assert postgres_engine.sync_engine.pool.checkedout() == 0
    with pytest.raises(InvalidRequestError, match="permanently closed"):
        await session.scalar(text("SELECT 1"))
    async with UnitOfWork(factory) as another_uow:
        assert await another_uow._get_session().scalar(text("SELECT 1")) == 1


async def test_task_cancellation_rolls_back_and_returns_connection(
    postgres_engine: AsyncEngine,
) -> None:
    factory = create_session_factory(postgres_engine)
    ready = asyncio.Event()

    async def operation() -> None:
        async with UnitOfWork(factory) as uow:
            session = uow._get_session()
            session.add(User(username="Cancelled", password_hash="test-password-hash"))
            await session.flush()
            ready.set()
            await asyncio.Event().wait()

    async with asyncio.TaskGroup() as group:
        task = group.create_task(operation())
        await asyncio.wait_for(ready.wait(), timeout=5)
        task.cancel()
    assert task.cancelled()
    assert postgres_engine.sync_engine.pool.checkedout() == 0
    async with factory() as session:
        assert (await session.scalars(select(User))).all() == []


async def test_units_of_work_have_independent_transactions(
    postgres_engine: AsyncEngine,
) -> None:
    factory = create_session_factory(postgres_engine)
    async with UnitOfWork(factory) as first:
        first_session = first._get_session()
        first_session.add(
            User(username="Discarded", password_hash="test-password-hash")
        )
        await first_session.flush()
        async with UnitOfWork(factory) as second:
            second_session = second._get_session()
            assert first_session is not second_session
            assert (await second_session.scalars(select(User))).all() == []
            second_session.add(
                User(username="Kept", password_hash="test-password-hash")
            )
            await second.commit()
    assert postgres_engine.sync_engine.pool.checkedout() == 0
    async with factory() as session:
        assert (await session.scalars(select(User.username))).all() == ["Kept"]
