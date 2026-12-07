from typing import Annotated

from fastapi import Header, Request

from core.dependencies import AuthSettingsDep
from core.exceptions import CSRFError


async def require_csrf(
    request: Request,
    settings: AuthSettingsDep,
    csrf_header: Annotated[
        str | None,
        Header(
            alias="X-CSRF-Protection",
            description="Required for session-changing requests. Use the value 1.",
        ),
    ] = None,
) -> None:
    if request.method in {"GET", "HEAD", "OPTIONS"}:
        return
    origins = request.headers.getlist("origin")
    csrf_headers = request.headers.getlist("x-csrf-protection")
    if (
        len(origins) != 1
        or origins[0] not in settings.allowed_origins
        or len(csrf_headers) != 1
        or csrf_header != "1"
    ):
        raise CSRFError
