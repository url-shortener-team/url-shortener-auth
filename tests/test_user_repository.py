from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker

from db.uow import UnitOfWork

pytestmark = pytest.mark.anyio


@pytest.mark.parametrize("after_exit", [False, True])
async def test_users_are_only_available_inside_open_uow(after_exit: bool) -> None:
    uow = UnitOfWork(async_sessionmaker())
    if after_exit:
        async with uow:
            pass
    with pytest.raises(RuntimeError, match="only available inside"):
        _ = uow.users


@pytest.mark.parametrize(
    ("method", "arguments"),
    [
        ("create", {"username": "Alice", "password_hash": "test-password-hash"}),
        (
            "create_with_unique_username",
            {"username": "Alice", "password_hash": "test-password-hash"},
        ),
        ("find_by_id", {"user_id": uuid4()}),
        ("get_by_id", {"user_id": uuid4()}),
        ("find_by_username", {"username": "Alice"}),
        ("get_by_username", {"username": "Alice"}),
        ("find_by_github_user_id", {"github_user_id": 123}),
        ("get_by_github_user_id", {"github_user_id": 123}),
        (
            "get_or_create_by_github_user_id",
            {"github_user_id": 123, "username": "github:123"},
        ),
    ],
)
async def test_retained_repository_cannot_be_used_after_exit(
    method: str, arguments: dict[str, object]
) -> None:
    async with UnitOfWork(async_sessionmaker()) as uow:
        repository = uow.users
    with pytest.raises(RuntimeError, match="only available inside"):
        await getattr(repository, method)(**arguments)
