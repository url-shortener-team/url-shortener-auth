from fastapi import APIRouter, Depends, Response, status

from core.dependencies import ApiKeyServiceDep, require_internal_service_token
from schemas.api_keys import VerifyApiKeyRequest, VerifyApiKeyResponse
from schemas.errors import ErrorResponse

router = APIRouter(
    prefix="/internal/api-keys",
    tags=["Internal API Keys"],
    dependencies=[Depends(require_internal_service_token)],
    responses={
        status.HTTP_401_UNAUTHORIZED: {
            "model": ErrorResponse,
            "description": "Valid service credentials and an active API key are required.",
        }
    },
)


@router.post("/verify")
async def verify_api_key(
    request: VerifyApiKeyRequest, service: ApiKeyServiceDep, response: Response
) -> VerifyApiKeyResponse:
    verified = await service.verify(request.api_key.get_secret_value())
    response.headers["Cache-Control"] = "no-store"
    return verified
