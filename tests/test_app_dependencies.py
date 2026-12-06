import os
import socket
from pathlib import Path
from typing import Annotated
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError

from core.config import DatabaseSettings, Settings
from core.dependencies import UOWDep, get_database_settings
from db.uow import UnitOfWork
from main import create_app


def make_application(*, debug: bool = False, port: int = 5432) -> FastAPI:
    application = create_app(Settings(_env_file=None, app_debug=debug))
    settings = DatabaseSettings(
        _env_file=None, host="127.0.0.1", port=port, password="test-password"
    )
    application.dependency_overrides[get_database_settings] = lambda: settings
    return application


def test_dependency_provides_open_uow_once_per_request_and_closes_it() -> None:
    application = make_application()
    received: list[UnitOfWork] = []

    class ProbeService:
        def __init__(self, uow: UnitOfWork) -> None:
            self.uow = uow
            _ = uow.users
            received.append(uow)

    async def get_service(uow: UOWDep) -> ProbeService:
        return ProbeService(uow)

    @application.get("/probe")
    async def endpoint(
        service: Annotated[ProbeService, Depends(get_service)], uow: UOWDep
    ) -> dict[str, bool]:
        return {"same_uow": service.uow is uow}

    with TestClient(application) as client:
        for _ in range(2):
            assert client.get("/probe").json() == {"same_uow": True}
            with pytest.raises(RuntimeError, match="only available inside"):
                _ = received[-1].users
        assert received[0] is not received[1]


@pytest.mark.parametrize("raise_in_service", [False, True])
def test_dependency_disposes_engine_after_success_or_failure(
    raise_in_service: bool,
) -> None:
    application = make_application()

    @application.get("/dispose")
    async def endpoint(uow: UOWDep) -> None:
        _ = uow.users
        if raise_in_service:
            raise RuntimeError("test service failure")

    with patch(
        "core.dependencies.create_engine", return_value=AsyncMock()
    ) as make_engine:
        engine = make_engine.return_value
        with TestClient(application, raise_server_exceptions=False) as client:
            response = client.get("/dispose")
            assert response.status_code == (500 if raise_in_service else 200)
            engine.dispose.assert_awaited_once()


def test_database_settings_are_required_by_dependency(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    for name in tuple(os.environ):
        if name.startswith("POSTGRES_"):
            monkeypatch.delenv(name)
    application = create_app(Settings(_env_file=None))
    get_database_settings.cache_clear()

    @application.get("/required")
    async def endpoint(uow: UOWDep) -> None:
        pytest.fail("Missing database settings must prevent dependency resolution")

    try:
        with TestClient(application) as client, pytest.raises(ValidationError):
            client.get("/required")
    finally:
        get_database_settings.cache_clear()


def test_unavailable_database_uses_existing_internal_error_handler() -> None:
    with socket.socket() as reserved_port:
        reserved_port.bind(("127.0.0.1", 0))
        application = make_application(port=reserved_port.getsockname()[1])

        class LookupService:
            def __init__(self, uow: UnitOfWork) -> None:
                self.uow = uow

            async def lookup(self) -> None:
                await self.uow.users.find_by_username("Alice")

        async def get_service(uow: UOWDep) -> LookupService:
            return LookupService(uow)

        @application.get("/lookup")
        async def endpoint(
            service: Annotated[LookupService, Depends(get_service)],
        ) -> None:
            await service.lookup()

        with TestClient(application, raise_server_exceptions=False) as client:
            response = client.get("/lookup")
            assert response.status_code == 500
            assert response.json() == {
                "code": "internal_error",
                "message": "Internal server error. Please try again later.",
            }
            assert "test-password" not in response.text
            assert "Traceback" not in response.text


def test_dependency_cleanup_error_is_handled_before_response_is_sent() -> None:
    application = make_application()

    @application.get("/cleanup")
    async def endpoint(uow: UOWDep) -> dict[str, bool]:
        uow._get_session().close = AsyncMock(
            side_effect=PoolTimeoutError("private-token")
        )
        return {"success": True}

    with TestClient(application, raise_server_exceptions=False) as client:
        response = client.get("/cleanup")
    assert response.status_code == 500
    assert response.json()["code"] == "internal_error"
    assert "private-token" not in response.text
