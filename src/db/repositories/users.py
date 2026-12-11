from collections.abc import Callable
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from core.exceptions import ConflictError, NotFoundError
from db.models.user import User


class UserRepository:
    def __init__(self, session_provider: Callable[[], AsyncSession]) -> None:
        self._session_provider = session_provider

    async def create(
        self,
        *,
        username: str,
        password_hash: str | None = None,
        github_user_id: int | None = None,
    ) -> User:
        session = self._session_provider()
        user = User(
            username=username,
            password_hash=password_hash,
            github_user_id=github_user_id,
        )
        session.add(user)
        await session.flush()
        return user

    async def create_with_unique_username(
        self,
        *,
        username: str,
        password_hash: str | None = None,
        github_user_id: int | None = None,
    ) -> User:
        session = self._session_provider()
        statement = (
            insert(User)
            .values(
                username=username,
                password_hash=password_hash,
                github_user_id=github_user_id,
            )
            .on_conflict_do_nothing(index_elements=[func.lower(User.username)])
            .returning(User)
        )
        user = await session.scalar(statement)
        if user is None:
            raise ConflictError
        return user

    async def find_by_id(self, user_id: UUID) -> User | None:
        return await self._session_provider().get(User, user_id)

    async def get_or_create_by_github_user_id(
        self, *, github_user_id: int, username: str
    ) -> User:
        statement = (
            insert(User)
            .values(username=username, github_user_id=github_user_id)
            .on_conflict_do_update(
                index_elements=[User.github_user_id],
                set_={"github_user_id": github_user_id},
            )
            .returning(User)
            .execution_options(populate_existing=True)
        )
        return (await self._session_provider().scalars(statement)).one()

    async def get_by_id(self, user_id: UUID) -> User:
        user = await self.find_by_id(user_id)
        if user is None:
            raise NotFoundError
        return user

    async def find_by_username(self, username: str) -> User | None:
        statement = select(User).where(
            func.lower(User.username) == func.lower(username)
        )
        return await self._session_provider().scalar(statement)

    async def get_by_username(self, username: str) -> User:
        user = await self.find_by_username(username)
        if user is None:
            raise NotFoundError
        return user

    async def find_by_github_user_id(self, github_user_id: int) -> User | None:
        statement = select(User).where(User.github_user_id == github_user_id)
        return await self._session_provider().scalar(statement)

    async def get_by_github_user_id(self, github_user_id: int) -> User:
        user = await self.find_by_github_user_id(github_user_id)
        if user is None:
            raise NotFoundError
        return user
