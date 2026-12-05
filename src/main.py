from importlib.metadata import version

from fastapi import FastAPI

from core.config import Settings


def create_app(settings: Settings | None = None) -> FastAPI:
    if settings is None:
        settings = Settings()

    application = FastAPI(
        title=settings.app_name,
        version=version("url-shortener-auth"),
        debug=settings.app_debug,
        docs_url="/docs" if settings.app_docs_enabled else None,
        redoc_url="/redoc" if settings.app_docs_enabled else None,
        openapi_url="/openapi.json" if settings.app_docs_enabled else None,
    )
    application.state.settings = settings
    return application


app = create_app()
