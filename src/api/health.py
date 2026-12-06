from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status

from core.dependencies import UOWDep
from schemas.errors import ErrorResponse
from schemas.health import HealthResponse
from services.health import HealthService

router = APIRouter(tags=["Health"])


async def get_health_service(uow: UOWDep) -> HealthService:
    return HealthService(uow)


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
async def ready(
    service: Annotated[HealthService, Depends(get_health_service)],
) -> HealthResponse:
    if not await service.is_ready():
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE)
    return HealthResponse()
