from starlette.datastructures import Headers
from starlette.middleware.cors import CORSMiddleware as StarletteCORSMiddleware
from starlette.responses import JSONResponse, Response

from schemas.errors import ErrorResponse


class CORSMiddleware(StarletteCORSMiddleware):
    def preflight_response(self, request_headers: Headers) -> Response:
        response = super().preflight_response(request_headers)
        if response.status_code != 400:
            return response
        headers = dict(response.headers)
        headers.pop("content-type", None)
        headers.pop("content-length", None)
        error = ErrorResponse(
            code="cors_rejected", message="CORS preflight request was rejected."
        )
        return JSONResponse(error.model_dump(), status_code=400, headers=headers)
