from datetime import UTC, datetime
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker

from db.uow import UnitOfWork

pytestmark = pytest.mark.anyio


@pytest.mark.parametrize("repository_name", ["api_keys", "refresh_tokens"])
@pytest.mark.parametrize("after_exit", [False, True])
async def test_token_repositories_require_open_uow(
    repository_name: str, after_exit: bool
) -> None:
    uow = UnitOfWork(async_sessionmaker())
    if after_exit:
        async with uow:
            pass
    with pytest.raises(RuntimeError, match="only available inside"):
        getattr(uow, repository_name)


@pytest.mark.parametrize("repository_name", ["api_keys", "refresh_tokens"])
@pytest.mark.parametrize(
    "method", ["find_by_id", "get_by_id", "find_by_hash", "get_by_hash"]
)
async def test_retained_token_repository_cannot_read_after_exit(
    repository_name: str, method: str
) -> None:
    async with UnitOfWork(async_sessionmaker()) as uow:
        repository = getattr(uow, repository_name)
    argument = uuid4() if method.endswith("_id") else "test-hash"
    with pytest.raises(RuntimeError, match="only available inside"):
        await getattr(repository, method)(argument)


@pytest.mark.parametrize("repository_name", ["api_keys", "refresh_tokens"])
async def test_retained_token_repository_cannot_create_or_revoke_after_exit(
    repository_name: str,
) -> None:
    user_id = uuid4()
    timestamp = datetime.now(UTC)
    async with UnitOfWork(async_sessionmaker()) as uow:
        repository = getattr(uow, repository_name)
    create_arguments = (
        {"user_id": user_id, "name": "Key", "key_hash": "test-hash"}
        if repository_name == "api_keys"
        else {"user_id": user_id, "token_hash": "test-hash", "expires_at": timestamp}
    )
    revoke_arguments = {"revoked_at": timestamp}
    if repository_name == "api_keys":
        revoke_arguments["user_id"] = user_id
    with pytest.raises(RuntimeError, match="only available inside"):
        await repository.create(**create_arguments)
    with pytest.raises(RuntimeError, match="only available inside"):
        await repository.revoke(uuid4(), **revoke_arguments)


async def test_retained_api_key_repository_cannot_list_after_exit() -> None:
    async with UnitOfWork(async_sessionmaker()) as uow:
        repository = uow.api_keys
    with pytest.raises(RuntimeError, match="only available inside"):
        await repository.get_active_by_user_id(uuid4())


async def test_retained_refresh_repository_cannot_lock_after_exit() -> None:
    async with UnitOfWork(async_sessionmaker()) as uow:
        repository = uow.refresh_tokens
    with pytest.raises(RuntimeError, match="only available inside"):
        await repository.find_by_hash_for_update("test-hash")
