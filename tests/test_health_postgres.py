import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from core.config import DatabaseSettings, Settings
from core.dependencies import get_database_settings
from db.session import create_engine
from main import create_app

pytestmark = [pytest.mark.anyio, pytest.mark.postgres]


async def test_ready_checks_connection_without_requiring_application_tables(
    empty_postgres_engine: AsyncEngine, postgres_settings: DatabaseSettings
) -> None:
    application = create_app(Settings(_env_file=None))
    application.dependency_overrides[get_database_settings] = lambda: (
        postgres_settings.model_copy(update={"db": empty_postgres_engine.url.database})
    )
    with TestClient(application) as client:
        assert client.get("/health").json() == {"status": "ok"}
        response = client.get("/ready")
        assert response.status_code == 200
        assert response.json() == {"status": "ok"}
    async with empty_postgres_engine.connect() as connection:
        assert await connection.scalar(text("SELECT to_regnamespace('auth')")) is None


@pytest.mark.parametrize("debug", [False, True])
async def test_ready_reports_invalid_database_credentials_without_details(
    empty_postgres_engine: AsyncEngine, postgres_settings: DatabaseSettings, debug: bool
) -> None:
    application = create_app(Settings(_env_file=None, app_debug=debug))
    application.dependency_overrides[get_database_settings] = lambda: (
        postgres_settings.model_copy(
            update={
                "db": empty_postgres_engine.url.database,
                "password": SecretStr("private-wrong-password"),
            }
        )
    )
    with TestClient(application) as client:
        assert client.get("/health").status_code == 200
        response = client.get("/ready")
        assert response.status_code == 503
        assert response.json()["code"] == "service_unavailable"
        assert "private-wrong-password" not in response.text
        assert "Traceback" not in response.text


async def test_readiness_tracks_database_availability_and_recovery(
    empty_postgres_engine: AsyncEngine, postgres_settings: DatabaseSettings
) -> None:
    engine = empty_postgres_engine
    application = create_app(Settings(_env_file=None))
    application.dependency_overrides[get_database_settings] = lambda: (
        postgres_settings.model_copy(update={"db": engine.url.database})
    )
    control_engine = create_engine(postgres_settings)
    try:
        async with control_engine.connect() as control_connection:
            await control_connection.execution_options(isolation_level="AUTOCOMMIT")
            with TestClient(application) as client:
                assert client.get("/ready").status_code == 200
                await control_connection.execute(
                    text(
                        f'ALTER DATABASE "{engine.url.database}" ALLOW_CONNECTIONS false'
                    )
                )
                try:
                    assert client.get("/health").status_code == 200
                    assert client.get("/ready").status_code == 503
                finally:
                    await control_connection.execute(
                        text(
                            f'ALTER DATABASE "{engine.url.database}" ALLOW_CONNECTIONS true'
                        )
                    )
                assert client.get("/ready").json() == {"status": "ok"}
    finally:
        await control_engine.dispose()
