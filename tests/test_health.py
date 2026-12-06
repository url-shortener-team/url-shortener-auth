import asyncio
import socket
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from core.config import DatabaseSettings, Settings
from core.dependencies import get_database_settings
from db.repositories.health import HealthRepository
from db.uow import UnitOfWork
from main import create_app


@pytest.mark.parametrize("docs_enabled", [False, True])
def test_health_is_available_without_database_or_docs(docs_enabled: bool) -> None:
    application = create_app(Settings(_env_file=None, app_docs_enabled=docs_enabled))
    application.dependency_overrides[get_database_settings] = lambda: pytest.fail(
        "Health must not request database settings"
    )
    with TestClient(application) as client:
        response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


@pytest.mark.parametrize("debug", [False, True])
def test_unreachable_postgres_makes_ready_unavailable_but_health_stays_ok(
    debug: bool,
) -> None:
    with socket.socket() as reserved_port:
        reserved_port.bind(("127.0.0.1", 0))
        settings = DatabaseSettings(
            _env_file=None,
            host="127.0.0.1",
            port=reserved_port.getsockname()[1],
            password="private-test-password",
        )
        application = create_app(Settings(_env_file=None, app_debug=debug))
        application.dependency_overrides[get_database_settings] = lambda: settings
        with TestClient(application) as client:
            assert client.get("/health").status_code == 200
            response = client.get("/ready")
            assert response.status_code == 503
            assert response.json() == {
                "code": "service_unavailable",
                "message": "Service temporarily unavailable. Please try again later.",
            }
            assert "private-test-password" not in response.text
            assert "Traceback" not in response.text
            assert client.get("/health").json() == {"status": "ok"}


def test_health_openapi_describes_success_and_readiness_failure() -> None:
    application = create_app(Settings(_env_file=None))
    with TestClient(application) as client:
        schema = client.get("/openapi.json").json()
    for path in ("/health", "/ready"):
        assert schema["paths"][path]["get"]["responses"]["200"]["content"][
            "application/json"
        ]["schema"] == {"$ref": "#/components/schemas/HealthResponse"}
    assert schema["paths"]["/ready"]["get"]["responses"]["503"]["content"][
        "application/json"
    ]["schema"] == {"$ref": "#/components/schemas/ErrorResponse"}


@pytest.mark.anyio
@pytest.mark.parametrize("after_exit", [False, True])
async def test_health_repository_requires_open_uow(after_exit: bool) -> None:
    uow = UnitOfWork(async_sessionmaker())
    if after_exit:
        async with uow:
            pass
    with pytest.raises(RuntimeError, match="only available inside"):
        _ = uow.health


@pytest.mark.anyio
async def test_retained_health_repository_cannot_check_after_exit() -> None:
    async with UnitOfWork(async_sessionmaker()) as uow:
        repository = uow.health
    with pytest.raises(RuntimeError, match="only available inside"):
        await repository.get_connection_status()


@pytest.mark.anyio
async def test_health_check_does_not_swallow_task_cancellation() -> None:
    session = AsyncMock(spec=AsyncSession)
    session.scalar.side_effect = asyncio.CancelledError
    repository = HealthRepository(lambda: session)
    with pytest.raises(asyncio.CancelledError):
        await repository.get_connection_status()


@pytest.mark.anyio
async def test_health_check_timeout_returns_not_ready() -> None:
    session = AsyncMock(spec=AsyncSession)
    session.scalar.side_effect = TimeoutError("private-database-details")
    repository = HealthRepository(lambda: session)
    assert await repository.get_connection_status() is False
