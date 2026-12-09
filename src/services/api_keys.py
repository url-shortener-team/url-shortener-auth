from uuid import UUID

from db.uow import UnitOfWork
from schemas.api_keys import CreateApiKeyRequest, CreatedApiKeyResponse
from utils.api_keys import generate_api_key, hash_api_key


class ApiKeyService:
    def __init__(self, uow: UnitOfWork) -> None:
        self._uow = uow

    async def create(
        self, user_id: UUID, request: CreateApiKeyRequest
    ) -> CreatedApiKeyResponse:
        raw_key = generate_api_key()
        key = await self._uow.api_keys.create(
            user_id=user_id, name=request.name, key_hash=hash_api_key(raw_key)
        )
        response = CreatedApiKeyResponse(
            id=key.id, name=key.name, created_at=key.created_at, key=raw_key
        )
        await self._uow.commit()
        return response
