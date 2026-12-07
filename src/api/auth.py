from fastapi import APIRouter, Depends, status

from api.dependencies import require_csrf
from schemas.errors import ErrorResponse

router = APIRouter(
    prefix="/api/v1/auth",
    tags=["Auth"],
    dependencies=[Depends(require_csrf)],
    responses={
        status.HTTP_403_FORBIDDEN: {
            "model": ErrorResponse,
            "description": "CSRF verification failed.",
        }
    },
)
