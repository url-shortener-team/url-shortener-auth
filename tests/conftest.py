import os
import secrets
import shutil
import subprocess
import time
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest
from alembic import command
from alembic.config import Config
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.serialization import (
    Encoding,
    NoEncryption,
    PrivateFormat,
    PublicFormat,
)
from fastapi import FastAPI
from sqlalchemy import Connection, text
from sqlalchemy.ext.asyncio import AsyncEngine

from core.config import (
    AuthSettings,
    DatabaseSettings,
    InternalServiceSettings,
    JWTSettings,
    Settings,
)
from core.dependencies import (
    get_auth_settings,
    get_internal_service_settings,
    get_jwt_manager,
    get_jwt_settings,
)
from db.session import create_engine


def pytest_configure(config: pytest.Config) -> None:
    environment = {
        "GITHUB_CLIENT_ID": "example-client-id",
        "GITHUB_CLIENT_SECRET": "example-client-secret",
        "GITHUB_REDIRECT_URI": "https://auth.example.test/api/v1/auth/github/callback",
        "GITHUB_FRONTEND_REDIRECT_URI": "https://app.example.test/auth/callback",
        "GITHUB_SESSION_SECRET_KEY": "example-session-signing-key-for-tests-only",
        "GITHUB_STATE_TTL_SECONDS": "600",
        "GITHUB_HTTP_TIMEOUT_SECONDS": "5",
        "GITHUB_COOKIE_NAME": "github_oauth",
        "GITHUB_COOKIE_PATH": "/api/v1/auth/github",
        "GITHUB_COOKIE_SECURE": "true",
    }
    patch = pytest.MonkeyPatch()
    for name, value in environment.items():
        patch.setenv(name, value)
    config.add_cleanup(patch.undo)


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture(scope="session")
def registration_jwt_settings() -> JWTSettings:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    return JWTSettings(
        _env_file=None,
        private_key=key.private_bytes(
            Encoding.PEM, PrivateFormat.PKCS8, NoEncryption()
        ).decode(),
        public_key=key.public_key()
        .public_bytes(Encoding.PEM, PublicFormat.SubjectPublicKeyInfo)
        .decode(),
        algorithm="RS256",
        issuer="url-shortener-auth",
        audience="url-shortener-api",
        access_token_ttl_seconds=900,
    )


@pytest.fixture
def registration_auth_settings() -> AuthSettings:
    return AuthSettings(
        _env_file=None,
        allowed_origins=["https://app.example.test"],
        cookie_name="refresh_token",
        cookie_path="/api/v1/auth",
        cookie_secure=True,
        cookie_samesite="lax",
        refresh_token_ttl_seconds=604800,
    )


@pytest.fixture
def registration_app(
    monkeypatch: pytest.MonkeyPatch,
    registration_auth_settings: AuthSettings,
    registration_jwt_settings: JWTSettings,
) -> Iterator[FastAPI]:
    get_auth_settings.cache_clear()
    get_jwt_settings.cache_clear()
    get_jwt_manager.cache_clear()
    monkeypatch.setattr(
        "core.dependencies.AuthSettings", lambda: registration_auth_settings
    )
    monkeypatch.setattr(
        "core.dependencies.JWTSettings", lambda: registration_jwt_settings
    )
    try:
        from main import create_app

        yield create_app(Settings(_env_file=None, app_debug=False))
    finally:
        get_auth_settings.cache_clear()
        get_jwt_settings.cache_clear()
        get_jwt_manager.cache_clear()


@pytest.fixture
def internal_service_settings() -> InternalServiceSettings:
    return InternalServiceSettings(
        _env_file=None, service_token="example-internal-service-token"
    )


@pytest.fixture
def internal_app(
    registration_app: FastAPI, internal_service_settings: InternalServiceSettings
) -> FastAPI:
    registration_app.dependency_overrides[get_internal_service_settings] = lambda: (
        internal_service_settings
    )
    return registration_app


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
def alembic_config() -> Config:
    return Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))


@pytest.fixture
async def empty_postgres_engine(
    postgres_settings: DatabaseSettings,
) -> AsyncIterator[AsyncEngine]:
    database_name = f"auth_test_{secrets.token_hex(8)}"
    admin_engine = create_engine(postgres_settings)
    engine = create_engine(postgres_settings.model_copy(update={"db": database_name}))
    try:
        async with admin_engine.connect() as connection:
            await connection.execution_options(isolation_level="AUTOCOMMIT")
            await connection.execute(text(f'CREATE DATABASE "{database_name}"'))
            try:
                yield engine
            finally:
                await engine.dispose()
                await connection.execute(
                    text(f'DROP DATABASE "{database_name}" WITH (FORCE)')
                )
    finally:
        await admin_engine.dispose()


@pytest.fixture
async def postgres_engine(
    empty_postgres_engine: AsyncEngine, alembic_config: Config
) -> AsyncEngine:
    def upgrade(connection: Connection) -> None:
        alembic_config.attributes["connection"] = connection
        command.upgrade(alembic_config, "head")

    async with empty_postgres_engine.begin() as connection:
        await connection.run_sync(upgrade)
    return empty_postgres_engine
