import asyncio
import os
from pathlib import Path

import pytest
from pydantic import ValidationError

from core.config import DatabaseSettings
from db.session import create_engine, create_session_factory


@pytest.fixture(autouse=True)
def clear_postgres_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in tuple(os.environ):
        if name.startswith("POSTGRES_"):
            monkeypatch.delenv(name)


def test_password_is_required() -> None:
    with pytest.raises(ValidationError):
        DatabaseSettings(_env_file=None)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("host", ""),
        ("db", ""),
        ("user", ""),
        ("password", ""),
        ("port", 0),
        ("port", 65536),
        ("port", "not-a-port"),
    ],
)
def test_invalid_database_settings_are_rejected(field: str, value: object) -> None:
    values = {"password": "private-password", field: value}
    with pytest.raises(ValidationError) as caught:
        DatabaseSettings(_env_file=None, **values)

    assert "input_value=" not in str(caught.value)
    assert "private-password" not in str(caught.value)


def test_database_password_is_hidden() -> None:
    settings = DatabaseSettings(_env_file=None, password="private-password")

    assert "private-password" not in repr(settings)
    assert "private-password" not in settings.model_dump_json()
    assert settings.password.get_secret_value() == "private-password"


def test_environment_overrides_dotenv_and_explicit_values_override_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text(
        "POSTGRES_HOST=from-file\n"
        "POSTGRES_PORT=55432\n"
        "POSTGRES_DB=local_database\n"
        "POSTGRES_USER=local_user\n"
        "POSTGRES_PASSWORD=file-password\n"
        "UNRELATED_SETTING=ignored\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("POSTGRES_HOST", "from-environment")
    monkeypatch.setenv("POSTGRES_PASSWORD", "environment-password")

    settings = DatabaseSettings(_env_file=env_file)
    assert settings.host == "from-environment"
    assert settings.port == 55432
    assert settings.db == "local_database"
    assert settings.user == "local_user"
    assert settings.password.get_secret_value() == "environment-password"
    assert (
        DatabaseSettings(_env_file=env_file, host="explicit-host").host
        == "explicit-host"
    )


def test_database_url_preserves_special_characters_and_hides_password() -> None:
    async def check() -> None:
        password = "private:p@ss/word?#%"
        settings = DatabaseSettings(
            _env_file=None,
            host="localhost",
            port=55432,
            db="auth_database",
            user="app@local",
            password=password,
        )
        engine = create_engine(settings)
        try:
            assert engine.url.drivername == "postgresql+asyncpg"
            assert engine.url.username == "app@local"
            assert engine.url.password == password
            assert engine.url.database == "auth_database"
            assert engine.url.port == 55432
            assert password not in str(engine.url)
        finally:
            await engine.dispose()

    asyncio.run(check())


def test_session_factory_creates_independent_sessions_without_connecting() -> None:
    async def check() -> None:
        engine = create_engine(
            DatabaseSettings(_env_file=None, password="private-password")
        )
        try:
            factory = create_session_factory(engine)
            async with factory() as first, factory() as second:
                assert first is not second
                assert first.bind is engine
                assert second.bind is engine
                assert not first.in_transaction()
                assert not second.in_transaction()
                assert first.sync_session.expire_on_commit is False
        finally:
            await engine.dispose()

    asyncio.run(check())
