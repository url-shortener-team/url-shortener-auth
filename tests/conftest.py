import os
import secrets
import shutil
import subprocess
import time
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine
from sqlalchemy.schema import CreateSchema

from core.config import DatabaseSettings
from db.models.base import Base
from db.session import create_engine


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture(scope="session")
def postgres_settings() -> Iterator[DatabaseSettings]:
    if os.environ.get("RUN_POSTGRES_TESTS") != "1":
        pytest.skip("Enable PostgreSQL tests with RUN_POSTGRES_TESTS=1")
    if shutil.which("docker") is None:
        pytest.fail("PostgreSQL tests require Docker CLI and postgres:16-alpine")

    container_id = None
    with TemporaryDirectory(prefix="auth-model-tests-") as directory:
        password = secrets.token_urlsafe(24)
        env_file = Path(directory) / "postgres.env"
        env_file.write_text(
            "POSTGRES_USER=app\n"
            "POSTGRES_DB=auth_models_test\n"
            f"POSTGRES_PASSWORD={password}\n",
            encoding="utf-8",
        )
        env_file.chmod(0o600)
        try:
            started = subprocess.run(
                [
                    "docker",
                    "run",
                    "--detach",
                    "--rm",
                    "--pull=never",
                    "--name",
                    f"url-shortener-auth-models-{secrets.token_hex(6)}",
                    "--env-file",
                    str(env_file),
                    "--publish",
                    "127.0.0.1::5432",
                    "--tmpfs",
                    "/var/lib/postgresql/data:rw",
                    "postgres:16-alpine",
                ],
                capture_output=True,
                text=True,
                check=True,
                timeout=30,
            )
            container_id = started.stdout.strip()
            env_file.unlink()
            deadline = time.monotonic() + 30
            while time.monotonic() < deadline:
                ready = subprocess.run(
                    [
                        "docker",
                        "exec",
                        container_id,
                        "pg_isready",
                        "-h",
                        "127.0.0.1",
                        "-U",
                        "app",
                        "-d",
                        "auth_models_test",
                    ],
                    capture_output=True,
                    timeout=5,
                )
                if ready.returncode == 0:
                    break
                time.sleep(0.25)
            else:
                pytest.fail("Temporary PostgreSQL did not become ready")
            published = subprocess.run(
                ["docker", "port", container_id, "5432/tcp"],
                capture_output=True,
                text=True,
                check=True,
                timeout=5,
            )
            port = int(published.stdout.strip().split(":")[-1])
            yield DatabaseSettings(
                _env_file=None,
                host="127.0.0.1",
                port=port,
                db="auth_models_test",
                user="app",
                password=password,
            )
        finally:
            if container_id:
                subprocess.run(
                    ["docker", "rm", "--force", container_id],
                    capture_output=True,
                    timeout=10,
                    check=True,
                )


@pytest.fixture
async def postgres_engine(
    postgres_settings: DatabaseSettings,
) -> AsyncIterator[AsyncEngine]:
    engine = create_engine(postgres_settings)
    try:
        async with engine.begin() as connection:
            await connection.execute(CreateSchema("auth", if_not_exists=True))
            await connection.run_sync(Base.metadata.create_all)
        yield engine
    finally:
        await engine.dispose()
