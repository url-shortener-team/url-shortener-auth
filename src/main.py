from fastapi import FastAPI
from starlette.datastructures import Secret
from starlette.middleware.sessions import SessionMiddleware
from starlette.types import ASGIApp

from api.api_keys import router as api_keys_router
from api.auth import router as auth_router
from api.cors import CORSMiddleware
from api.handlers import register_exception_handlers
from api.health import router as health_router
from api.internal import router as internal_router
from core.config import AuthSettings, Settings
from core.dependencies import get_auth_settings, get_github_settings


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

    auth_settings = get_auth_settings()
    github_settings = get_github_settings()
    if github_settings.cookie_name == auth_settings.cookie_name:
        raise ValueError("OAuth and Refresh Token cookies must have different names")

    application = Application(settings, auth_settings)
    application.add_middleware(
        SessionMiddleware,
        secret_key=Secret(github_settings.session_secret_key.get_secret_value()),
        session_cookie=github_settings.cookie_name,
        max_age=github_settings.state_ttl_seconds,
        path=github_settings.cookie_path,
        same_site="lax",
        https_only=github_settings.cookie_secure,
    )
    register_exception_handlers(application)
    application.include_router(health_router)
    application.include_router(auth_router)
    application.include_router(api_keys_router)
    application.include_router(internal_router)
    return application


app = create_app()
