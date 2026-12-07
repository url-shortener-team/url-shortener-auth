from collections.abc import Callable
from datetime import datetime
from uuid import UUID

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from core.exceptions import NotFoundError
from db.models.refresh_token import RefreshToken


class RefreshTokenRepository:
    def __init__(self, session_provider: Callable[[], AsyncSession]) -> None:
        self._session_provider = session_provider

    async def create(
        self, *, user_id: UUID, token_hash: str, expires_at: datetime
    ) -> RefreshToken:
        session = self._session_provider()
        token = RefreshToken(
            user_id=user_id, token_hash=token_hash, expires_at=expires_at
        )
        session.add(token)
        await session.flush()
        return token

    async def find_by_id(self, token_id: UUID) -> RefreshToken | None:
        return await self._session_provider().get(RefreshToken, token_id)

    async def get_by_id(self, token_id: UUID) -> RefreshToken:
        token = await self.find_by_id(token_id)
        if token is None:
            raise NotFoundError
        return token

    async def find_by_hash(self, token_hash: str) -> RefreshToken | None:
        statement = select(RefreshToken).where(RefreshToken.token_hash == token_hash)
        return await self._session_provider().scalar(statement)

    async def get_by_hash(self, token_hash: str) -> RefreshToken:
        token = await self.find_by_hash(token_hash)
        if token is None:
            raise NotFoundError
        return token

    async def find_by_hash_for_update(self, token_hash: str) -> RefreshToken | None:
        statement = (
            select(RefreshToken)
            .where(RefreshToken.token_hash == token_hash)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        return await self._session_provider().scalar(statement)

    async def revoke(self, token_id: UUID, *, revoked_at: datetime) -> RefreshToken:
        statement = (
            update(RefreshToken)
            .where(RefreshToken.id == token_id)
            .values(revoked_at=func.coalesce(RefreshToken.revoked_at, revoked_at))
            .returning(RefreshToken)
            .execution_options(populate_existing=True)
        )
        token = await self._session_provider().scalar(statement)
        if token is None:
            raise NotFoundError
        return token
