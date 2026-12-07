from fastapi import APIRouter, HTTPException, status

from core.dependencies import HealthServiceDep
from schemas.errors import ErrorResponse
from schemas.health import HealthResponse

router = APIRouter(tags=["Health"])


@router.get("/health")
async def health() -> HealthResponse:
    return HealthResponse()


@router.get(
    "/ready",
    responses={
        status.HTTP_503_SERVICE_UNAVAILABLE: {
            "model": ErrorResponse,
            "description": "PostgreSQL is unavailable",
        }
    },
)
async def ready(service: HealthServiceDep) -> HealthResponse:
    if not await service.is_ready():
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE)
    return HealthResponse()
