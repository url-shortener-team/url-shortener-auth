from datetime import UTC, datetime, timedelta
from typing import Annotated
from uuid import uuid4

import pytest
from fastapi import Depends
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncEngine

from core.config import DatabaseSettings, Settings
from core.dependencies import UOWDep, get_database_settings
from core.exceptions import NotFoundError
from db.models.api_key import ApiKey
from db.models.refresh_token import RefreshToken
from db.models.user import User
from db.session import create_session_factory
from db.uow import UnitOfWork
from main import create_app

pytestmark = [pytest.mark.anyio, pytest.mark.postgres]


class BundleService:
    def __init__(self, uow: UnitOfWork) -> None:
        self.uow = uow

    async def create(self, mode: str) -> dict[str, str]:
        user = await self.uow.users.create(
            username="Alice", password_hash="private-hash"
        )
        key = await self.uow.api_keys.create(
            user_id=user.id, name="Test key", key_hash="private-key-hash"
        )
        token = await self.uow.refresh_tokens.create(
            user_id=user.id,
            token_hash="private-token-hash",
            expires_at=datetime.now(UTC) + timedelta(days=7),
        )
        if mode == "conflict":
            await self.uow.users.create(username="alice", github_user_id=123)
        elif mode == "foreign_key":
            await self.uow.refresh_tokens.create(
                user_id=uuid4(),
                token_hash="orphan-hash",
                expires_at=datetime.now(UTC) + timedelta(days=7),
            )
        elif mode == "not_found":
            raise NotFoundError
        elif mode == "exception":
            raise RuntimeError("private-business-error")
        result = {
            "user_id": str(user.id),
            "key_id": str(key.id),
            "token_id": str(token.id),
        }
        if mode != "no_commit":
            await self.uow.commit()
        return result


async def get_bundle_service(uow: UOWDep) -> BundleService:
    return BundleService(uow)


@pytest.mark.parametrize(
    ("mode", "debug", "expected_status", "expected_code", "expected_count"),
    [
        ("commit", False, 200, None, 1),
        ("commit", True, 200, None, 1),
        ("no_commit", False, 200, None, 0),
        ("no_commit", True, 200, None, 0),
        ("conflict", False, 500, "internal_error", 0),
        ("foreign_key", False, 500, "internal_error", 0),
        ("not_found", False, 404, "not_found", 0),
        ("not_found", True, 404, "not_found", 0),
    ],
)
async def test_http_service_uses_open_uow_and_all_repositories_are_atomic(
    postgres_engine: AsyncEngine,
    postgres_settings: DatabaseSettings,
    mode: str,
    expected_status: int,
    expected_code: str | None,
    expected_count: int,
    debug: bool,
) -> None:
    application = create_app(Settings(_env_file=None, app_debug=debug))
    application.dependency_overrides[get_database_settings] = lambda: (
        postgres_settings.model_copy(update={"db": postgres_engine.url.database})
    )

    @application.post("/bundle/{mode}")
    async def endpoint(
        mode: str, service: Annotated[BundleService, Depends(get_bundle_service)]
    ) -> dict[str, str]:
        return await service.create(mode)

    with TestClient(application, raise_server_exceptions=False) as client:
        response = client.post(f"/bundle/{mode}")
        assert response.status_code == expected_status
        if expected_code is not None:
            assert response.json()["code"] == expected_code
            assert response.json()["message"]
        for secret in (
            "private-hash",
            "private-key-hash",
            "private-token-hash",
            "orphan-hash",
        ):
            assert secret not in response.text
        assert "Traceback" not in response.text
        async with create_session_factory(postgres_engine)() as session:
            for model in (User, ApiKey, RefreshToken):
                count = await session.scalar(select(func.count()).select_from(model))
                assert count == expected_count


async def test_unexpected_service_error_rolls_back_all_repositories(
    postgres_engine: AsyncEngine, postgres_settings: DatabaseSettings
) -> None:
    application = create_app(Settings(_env_file=None, app_debug=False))
    application.dependency_overrides[get_database_settings] = lambda: (
        postgres_settings.model_copy(update={"db": postgres_engine.url.database})
    )

    @application.post("/failure")
    async def endpoint(
        service: Annotated[BundleService, Depends(get_bundle_service)],
    ) -> dict[str, str]:
        return await service.create("exception")

    with TestClient(application, raise_server_exceptions=False) as client:
        response = client.post("/failure")
        assert response.status_code == 500
        assert response.json()["code"] == "internal_error"
        assert "private-business-error" not in response.text
        async with create_session_factory(postgres_engine)() as session:
            for model in (User, ApiKey, RefreshToken):
                assert (
                    await session.scalar(select(func.count()).select_from(model)) == 0
                )


async def test_invalid_database_credentials_use_existing_internal_error_handler(
    postgres_engine: AsyncEngine, postgres_settings: DatabaseSettings
) -> None:
    application = create_app(Settings(_env_file=None, app_debug=False))
    application.dependency_overrides[get_database_settings] = lambda: (
        postgres_settings.model_copy(
            update={
                "db": postgres_engine.url.database,
                "password": SecretStr("wrong-private-password"),
            }
        )
    )

    @application.post("/credentials")
    async def endpoint(
        service: Annotated[BundleService, Depends(get_bundle_service)],
    ) -> dict[str, str]:
        return await service.create("commit")

    with TestClient(application, raise_server_exceptions=False) as client:
        response = client.post("/credentials")
        assert response.status_code == 500
        assert response.json()["code"] == "internal_error"
        assert "wrong-private-password" not in response.text
        assert "Traceback" not in response.text
