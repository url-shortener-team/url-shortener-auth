import asyncio
import os
import socket
import sys
from pathlib import Path

import pytest
from httpx2 import AsyncClient, RequestError
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from core.config import DatabaseSettings

pytestmark = [pytest.mark.anyio, pytest.mark.postgres]
PROJECT_ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def server_port() -> int:
    with socket.socket() as reserved:
        reserved.bind(("127.0.0.1", 0))
        return int(reserved.getsockname()[1])


def server_environment(settings: DatabaseSettings, database: str) -> dict[str, str]:
    environment = dict(os.environ)
    environment.update(
        POSTGRES_HOST=settings.host,
        POSTGRES_PORT=str(settings.port),
        POSTGRES_DB=database,
        POSTGRES_USER=settings.user,
        POSTGRES_PASSWORD=settings.password.get_secret_value(),
        APP_DOCS_ENABLED="true",
        APP_DEBUG="false",
    )
    return environment


async def test_local_start_migrates_empty_database_and_restarts(
    empty_postgres_engine: AsyncEngine,
    postgres_settings: DatabaseSettings,
    server_port: int,
    tmp_path: Path,
) -> None:
    engine = empty_postgres_engine
    async with engine.begin() as connection:
        await connection.execute(text("CREATE SCHEMA links"))
        await connection.execute(
            text("CREATE TABLE links.control (id INTEGER PRIMARY KEY)")
        )
        await connection.execute(text("INSERT INTO links.control VALUES (42)"))
    environment = server_environment(postgres_settings, str(engine.url.database))
    for _ in range(2):
        process = await asyncio.create_subprocess_exec(
            sys.executable,
            str(PROJECT_ROOT / "src" / "start.py"),
            "--host",
            "127.0.0.1",
            "--port",
            str(server_port),
            cwd=tmp_path,
            env=environment,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        output = asyncio.create_task(process.communicate())
        try:
            async with AsyncClient(timeout=1) as client:
                for _ in range(100):
                    assert process.returncode is None, "Server stopped before startup"
                    try:
                        response = await client.get(
                            f"http://127.0.0.1:{server_port}/openapi.json"
                        )
                    except RequestError:
                        await asyncio.sleep(0.1)
                        continue
                    if response.status_code == 200:
                        break
                    await asyncio.sleep(0.1)
                else:
                    pytest.fail("Server did not start after migrations")
            async with engine.connect() as connection:
                assert (
                    await connection.scalar(
                        text("SELECT version_num FROM auth.alembic_version")
                    )
                    == "0001"
                )
                assert (
                    await connection.scalar(text("SELECT id FROM links.control")) == 42
                )
                assert (
                    await connection.scalar(
                        text("SELECT to_regclass('public.alembic_version')")
                    )
                    is None
                )
        finally:
            if process.returncode is None:
                process.terminate()
            try:
                await asyncio.wait_for(asyncio.shield(output), timeout=10)
            except TimeoutError:
                process.kill()
                await asyncio.wait_for(output, timeout=5)
                pytest.fail("Server did not stop on SIGTERM")


async def test_failed_local_start_does_not_launch_http_server(
    empty_postgres_engine: AsyncEngine,
    postgres_settings: DatabaseSettings,
    server_port: int,
    tmp_path: Path,
) -> None:
    environment = server_environment(
        postgres_settings, str(empty_postgres_engine.url.database)
    )
    environment["POSTGRES_PASSWORD"] = "incorrect-test-password"
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        str(PROJECT_ROOT / "src" / "start.py"),
        "--host",
        "127.0.0.1",
        "--port",
        str(server_port),
        cwd=tmp_path,
        env=environment,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        stdout, stderr = await asyncio.wait_for(process.communicate(), timeout=15)
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()
    assert process.returncode != 0
    assert b"Uvicorn running" not in stdout + stderr
    async with empty_postgres_engine.connect() as connection:
        assert await connection.scalar(text("SELECT to_regnamespace('auth')")) is None
