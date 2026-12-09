import os
from collections.abc import Iterator
from pathlib import Path

import pytest
from pydantic import ValidationError

from core.config import InternalServiceSettings
from core.dependencies import get_internal_service_settings


@pytest.fixture(autouse=True)
def clear_internal_settings(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    for name in tuple(os.environ):
        if name.startswith("INTERNAL_"):
            monkeypatch.delenv(name)
    get_internal_service_settings.cache_clear()
    yield
    get_internal_service_settings.cache_clear()


def test_internal_service_token_is_required() -> None:
    with pytest.raises(ValidationError):
        InternalServiceSettings(_env_file=None)


@pytest.mark.parametrize(
    "token",
    [
        "",
        " ",
        "\t",
        "\n",
        " private-service-value",
        "private-service-value ",
        "first second",
        None,
    ],
)
def test_empty_or_whitespace_internal_token_is_rejected(token: object) -> None:
    with pytest.raises(ValidationError) as caught:
        InternalServiceSettings(_env_file=None, service_token=token)
    assert "input_value" not in str(caught.value)
    if isinstance(token, str) and token.strip():
        assert token not in str(caught.value)


def test_internal_service_token_is_hidden_without_normalization() -> None:
    token = "Example_Internal-Service-Token_123"
    settings = InternalServiceSettings(_env_file=None, service_token=token)
    assert settings.service_token.get_secret_value() == token
    assert token not in repr(settings)
    assert token not in settings.model_dump_json()


def test_environment_overrides_dotenv_and_arguments_override_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env_file = tmp_path / "internal.env"
    env_file.write_text(
        "INTERNAL_SERVICE_TOKEN=token-from-file\nUNRELATED_SETTING=ignored\n"
    )
    assert (
        InternalServiceSettings(_env_file=env_file).service_token.get_secret_value()
        == "token-from-file"
    )
    monkeypatch.setenv("INTERNAL_SERVICE_TOKEN", "token-from-environment")
    assert (
        InternalServiceSettings(_env_file=env_file).service_token.get_secret_value()
        == "token-from-environment"
    )
    explicit = InternalServiceSettings(
        _env_file=env_file, service_token="explicit-token"
    )
    assert explicit.service_token.get_secret_value() == "explicit-token"
    assert set(InternalServiceSettings.model_fields) == {"service_token"}


def test_dependency_caches_settings_and_keeps_token_required(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "core.dependencies.InternalServiceSettings",
        lambda: InternalServiceSettings(_env_file=None),
    )
    with pytest.raises(ValidationError):
        get_internal_service_settings()
    monkeypatch.setenv("INTERNAL_SERVICE_TOKEN", "initial-service-token")
    first = get_internal_service_settings()
    monkeypatch.setenv("INTERNAL_SERVICE_TOKEN", "updated-service-token")
    assert get_internal_service_settings() is first
    assert first.service_token.get_secret_value() == "initial-service-token"
    get_internal_service_settings.cache_clear()
    assert (
        get_internal_service_settings().service_token.get_secret_value()
        == "updated-service-token"
    )
