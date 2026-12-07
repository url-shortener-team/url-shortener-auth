import logging

import pytest
from fastapi import FastAPI
from httpx2 import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine
from starlette.types import Receive, Scope, Send

from core.config import DatabaseSettings, JWTSettings
from core.dependencies import get_database_settings
from db.models.refresh_token import RefreshToken
from db.models.user import User
from db.session import create_session_factory
from utils.tokens import generate_refresh_token, hash_refresh_token

pytestmark = [pytest.mark.anyio, pytest.mark.postgres]


async def test_actual_database_error_does_not_leak_auth_secrets_to_server_logs(
    registration_app: FastAPI,
    registration_jwt_settings: JWTSettings,
    postgres_engine: AsyncEngine,
    postgres_settings: DatabaseSettings,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    registration_app.dependency_overrides[get_database_settings] = lambda: (
        postgres_settings.model_copy(update={"db": postgres_engine.url.database})
    )
    raw_token = generate_refresh_token()
    monkeypatch.setattr("services.auth.generate_refresh_token", lambda: raw_token)
    escaped_errors = []

    async def server(scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await registration_app(scope, receive, send)
        except Exception as error:
            escaped_errors.append(type(error).__name__)
            logging.getLogger("auth_test_server").exception(
                "Exception in ASGI application"
            )

    credentials = {"username": "Alice", "password": "example-password-for-log-audit"}
    async with AsyncClient(
        transport=ASGITransport(app=server),
        base_url="https://auth.example.test",
        headers={"Origin": "https://app.example.test", "X-CSRF-Protection": "1"},
    ) as client:
        registered = await client.post("/api/v1/auth/register", json=credentials)
        assert registered.status_code == 201
        failed = await client.post("/api/v1/auth/login", json=credentials)
        assert failed.status_code == 500
        assert failed.json()["code"] == "internal_error"
        assert "set-cookie" not in failed.headers
        assert client.cookies.get("refresh_token") == raw_token
    async with create_session_factory(postgres_engine)() as session:
        user = await session.scalar(select(User))
        tokens = (await session.scalars(select(RefreshToken))).all()
        assert len(tokens) == 1 and tokens[0].revoked_at is None
        password_hash = user.password_hash
    logs = "\n".join(logging.Formatter().format(record) for record in caplog.records)
    assert not escaped_errors
    assert "Unhandled application error (IntegrityError)." in logs
    for secret in (
        credentials["password"],
        password_hash,
        raw_token,
        hash_refresh_token(raw_token),
        registered.json()["access_token"],
        registration_jwt_settings.private_key.get_secret_value(),
    ):
        assert secret not in logs
        assert secret not in failed.text
