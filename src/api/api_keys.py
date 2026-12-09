from fastapi import APIRouter, Response, status

from core.dependencies import ApiKeyServiceDep, CurrentUserDep
from schemas.api_keys import ApiKeyResponse, CreateApiKeyRequest, CreatedApiKeyResponse
from schemas.errors import ErrorResponse

router = APIRouter(
    prefix="/api/v1/api-keys",
    tags=["API Keys"],
    responses={
        status.HTTP_401_UNAUTHORIZED: {
            "model": ErrorResponse,
            "description": "A valid Access Token and an existing user are required.",
        }
    },
)


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_api_key(
    request: CreateApiKeyRequest,
    user: CurrentUserDep,
    service: ApiKeyServiceDep,
    response: Response,
) -> CreatedApiKeyResponse:
    created = await service.create(user_id=user.id, request=request)
    response.headers["Cache-Control"] = "no-store"
    return created


@router.get("")
async def get_api_keys(
    user: CurrentUserDep, service: ApiKeyServiceDep, response: Response
) -> list[ApiKeyResponse]:
    keys = await service.get_active(user_id=user.id)
    response.headers["Cache-Control"] = "no-store"
    return keys
