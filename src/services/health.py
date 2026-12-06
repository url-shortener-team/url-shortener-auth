from db.uow import UnitOfWork


class HealthService:
    def __init__(self, uow: UnitOfWork) -> None:
        self._uow = uow

    async def is_ready(self) -> bool:
        return await self._uow.health.get_connection_status()
