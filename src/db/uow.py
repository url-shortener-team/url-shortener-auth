from types import TracebackType
from typing import Self

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from db.repositories.api_keys import ApiKeyRepository
from db.repositories.health import HealthRepository
from db.repositories.refresh_tokens import RefreshTokenRepository
from db.repositories.users import UserRepository


class UnitOfWork:
    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory
        self._session: AsyncSession | None = None
        self._users: UserRepository | None = None
        self._api_keys: ApiKeyRepository | None = None
        self._refresh_tokens: RefreshTokenRepository | None = None
        self._health: HealthRepository | None = None
        self._entered = False

    @property
    def users(self) -> UserRepository:
        self._get_session()
        if self._users is None:
            self._users = UserRepository(self._get_session)
        return self._users

    @property
    def api_keys(self) -> ApiKeyRepository:
        self._get_session()
        if self._api_keys is None:
            self._api_keys = ApiKeyRepository(self._get_session)
        return self._api_keys

    @property
    def refresh_tokens(self) -> RefreshTokenRepository:
        self._get_session()
        if self._refresh_tokens is None:
            self._refresh_tokens = RefreshTokenRepository(self._get_session)
        return self._refresh_tokens

    @property
    def health(self) -> HealthRepository:
        self._get_session()
        if self._health is None:
            self._health = HealthRepository(self._get_session)
        return self._health

    async def __aenter__(self) -> Self:
        if self._entered:
            raise RuntimeError("Create a new UnitOfWork for each context.")
        self._session = self._session_factory(close_resets_only=False)
        self._entered = True
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        session = self._get_session()
        self._session = None
        self._users = None
        self._api_keys = None
        self._refresh_tokens = None
        self._health = None
        try:
            await session.rollback()
        finally:
            await session.close()

    async def commit(self) -> None:
        await self._get_session().commit()

    async def rollback(self) -> None:
        await self._get_session().rollback()

    def _get_session(self) -> AsyncSession:
        if self._session is None:
            raise RuntimeError("UnitOfWork is only available inside its async context.")
        return self._session
