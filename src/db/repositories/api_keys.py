from collections.abc import Callable
from datetime import datetime
from uuid import UUID

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from core.exceptions import NotFoundError
from db.models.api_key import ApiKey


class ApiKeyRepository:
    def __init__(self, session_provider: Callable[[], AsyncSession]) -> None:
        self._session_provider = session_provider

    async def create(self, *, user_id: UUID, name: str, key_hash: str) -> ApiKey:
        session = self._session_provider()
        key = ApiKey(user_id=user_id, name=name, key_hash=key_hash)
        session.add(key)
        await session.flush()
        return key

    async def find_by_id(self, key_id: UUID) -> ApiKey | None:
        return await self._session_provider().get(ApiKey, key_id)

    async def get_by_id(self, key_id: UUID) -> ApiKey:
        key = await self.find_by_id(key_id)
        if key is None:
            raise NotFoundError
        return key

    async def find_by_hash(self, key_hash: str) -> ApiKey | None:
        statement = select(ApiKey).where(ApiKey.key_hash == key_hash)
        return await self._session_provider().scalar(statement)

    async def get_by_hash(self, key_hash: str) -> ApiKey:
        key = await self.find_by_hash(key_hash)
        if key is None:
            raise NotFoundError
        return key

    async def get_active_by_user_id(self, user_id: UUID) -> list[ApiKey]:
        statement = (
            select(ApiKey)
            .where(ApiKey.user_id == user_id, ApiKey.revoked_at.is_(None))
            .order_by(ApiKey.created_at, ApiKey.id)
        )
        return list((await self._session_provider().scalars(statement)).all())

    async def revoke(
        self, key_id: UUID, *, user_id: UUID, revoked_at: datetime
    ) -> ApiKey:
        statement = (
            update(ApiKey)
            .where(ApiKey.id == key_id, ApiKey.user_id == user_id)
            .values(revoked_at=func.coalesce(ApiKey.revoked_at, revoked_at))
            .returning(ApiKey)
            .execution_options(populate_existing=True)
        )
        key = await self._session_provider().scalar(statement)
        if key is None:
            raise NotFoundError
        return key
