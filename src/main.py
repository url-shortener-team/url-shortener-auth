from fastapi import FastAPI
from starlette.types import ASGIApp

from api.api_keys import router as api_keys_router
from api.auth import router as auth_router
from api.cors import CORSMiddleware
from api.handlers import register_exception_handlers
from api.health import router as health_router
from api.internal import router as internal_router
from core.config import AuthSettings, Settings
from core.dependencies import get_auth_settings


class Application(FastAPI):
    def __init__(self, settings: Settings, auth_settings: AuthSettings) -> None:
        super().__init__(
            title=settings.app_name,
            debug=settings.app_debug,
            docs_url="/docs" if settings.app_docs_enabled else None,
            redoc_url="/redoc" if settings.app_docs_enabled else None,
            openapi_url="/openapi.json" if settings.app_docs_enabled else None,
        )
        self._allowed_origins = auth_settings.allowed_origins

    def build_middleware_stack(self) -> ASGIApp:
        return CORSMiddleware(
            super().build_middleware_stack(),
            allow_origins=self._allowed_origins,
            allow_credentials=True,
            allow_methods=["GET", "POST", "DELETE"],
            allow_headers=["Authorization", "Content-Type", "X-CSRF-Protection"],
        )


def create_app(settings: Settings | None = None) -> FastAPI:
    if settings is None:
        settings = Settings()

    application = Application(settings, get_auth_settings())
    register_exception_handlers(application)
    application.include_router(health_router)
    application.include_router(auth_router)
    application.include_router(api_keys_router)
    application.include_router(internal_router)
    return application


app = create_app()
