from collections.abc import Callable

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession


class HealthRepository:
    def __init__(self, session_provider: Callable[[], AsyncSession]) -> None:
        self._session_provider = session_provider

    async def get_connection_status(self) -> bool:
        session = self._session_provider()
        try:
            return await session.scalar(select(1)) == 1
        except SQLAlchemyError, OSError, TimeoutError:
            return False
