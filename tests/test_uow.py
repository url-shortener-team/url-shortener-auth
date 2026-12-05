from unittest.mock import AsyncMock, MagicMock

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from db.uow import UnitOfWork

pytestmark = pytest.mark.anyio


@pytest.mark.parametrize("operation", ["commit", "rollback"])
@pytest.mark.parametrize("after_exit", [False, True])
async def test_transaction_operations_require_open_context(
    operation: str, after_exit: bool
) -> None:
    uow = UnitOfWork(async_sessionmaker())
    if after_exit:
        async with uow:
            pass
    with pytest.raises(RuntimeError, match="only available inside"):
        await getattr(uow, operation)()


async def test_context_cannot_be_nested_or_reopened() -> None:
    uow = UnitOfWork(async_sessionmaker())
    async with uow:
        with pytest.raises(RuntimeError, match="new UnitOfWork"):
            async with uow:
                pytest.fail("Nested context must not open")
        await uow.commit()
    with pytest.raises(RuntimeError, match="new UnitOfWork"):
        async with uow:
            pytest.fail("Closed context must not reopen")


@pytest.mark.parametrize("failing_operation", ["rollback", "close"])
async def test_cleanup_failure_closes_uow_and_attempts_session_close(
    failing_operation: str,
) -> None:
    session = AsyncMock(spec=AsyncSession)
    failure = RuntimeError("Cleanup failed")
    getattr(session, failing_operation).side_effect = failure
    factory = MagicMock(spec=async_sessionmaker, return_value=session)
    uow = UnitOfWork(factory)
    with pytest.raises(RuntimeError, match="Cleanup failed") as caught:
        async with uow:
            pass
    assert caught.value is failure
    session.close.assert_awaited_once()
    with pytest.raises(RuntimeError, match="only available inside"):
        await uow.commit()
