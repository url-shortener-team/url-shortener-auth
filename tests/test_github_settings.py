import os
from collections.abc import Iterator
from pathlib import Path

import pytest
from pydantic import ValidationError

from core.config import GitHubSettings
from core.dependencies import get_github_settings


@pytest.fixture(autouse=True)
def clear_github_environment(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    for name in tuple(os.environ):
        if name.startswith("GITHUB_"):
            monkeypatch.delenv(name)
    get_github_settings.cache_clear()
    yield
    get_github_settings.cache_clear()


@pytest.fixture
def github_config() -> dict[str, str]:
    return {
        "client_id": "example-client-id",
        "client_secret": "example-client-secret",
        "redirect_uri": "https://auth.example.test/api/v1/auth/github/callback",
        "frontend_redirect_uri": "https://app.example.test/auth/callback",
        "session_secret_key": "example-session-signing-key-for-tests-only",
    }


@pytest.mark.parametrize(
    "missing",
    [
        "client_id",
        "client_secret",
        "redirect_uri",
        "frontend_redirect_uri",
        "session_secret_key",
    ],
)
def test_required_oauth_settings_have_no_fallback(
    github_config: dict[str, str], missing: str
) -> None:
    del github_config[missing]
    with pytest.raises(ValidationError):
        GitHubSettings(_env_file=None, **github_config)


def test_oauth_defaults_and_secret_masking(github_config: dict[str, str]) -> None:
    settings = GitHubSettings(_env_file=None, **github_config)
    assert settings.state_ttl_seconds == 600
    assert settings.http_timeout_seconds == 5.0
    assert settings.cookie_name == "github_oauth"
    assert settings.cookie_path == "/api/v1/auth/github"
    assert settings.cookie_secure is True
    for field in ("client_secret", "session_secret_key"):
        assert getattr(settings, field).get_secret_value() == github_config[field]
        assert github_config[field] not in repr(settings)
        assert github_config[field] not in settings.model_dump_json()


@pytest.mark.parametrize(
    "changes",
    [
        {"client_id": ""},
        {"client_id": "client id"},
        {"client_secret": ""},
        {"client_secret": " secret"},
        {"session_secret_key": "x" * 31},
        {"session_secret_key": " " * 32},
        {"state_ttl_seconds": 0},
        {"state_ttl_seconds": -1},
        {"http_timeout_seconds": 0},
        {"http_timeout_seconds": -1},
        {"http_timeout_seconds": float("inf")},
        {"http_timeout_seconds": float("nan")},
        {"cookie_name": ""},
        {"cookie_name": "session; other=value"},
        {"cookie_path": "github"},
        {"cookie_path": "/github\r\nHeader: value"},
    ],
)
def test_invalid_oauth_config_is_rejected_without_exposing_secrets(
    github_config: dict[str, str], changes: dict[str, object]
) -> None:
    with pytest.raises(ValidationError) as caught:
        GitHubSettings(_env_file=None, **(github_config | changes))
    assert "input_value" not in str(caught.value)
    assert github_config["client_secret"] not in str(caught.value)
    assert github_config["session_secret_key"] not in str(caught.value)


@pytest.mark.parametrize("field", ["redirect_uri", "frontend_redirect_uri"])
@pytest.mark.parametrize(
    "url",
    [
        "/auth/callback",
        "//example.test/callback",
        "javascript:alert(1)",
        "ftp://example.test/callback",
        "https://user:password@example.test/callback",
        "https://*.example.test/callback",
        "https://example.test/callback?return_to=https://other.test",
        "https://example.test/callback#token",
    ],
)
def test_redirect_urls_are_fixed_absolute_http_urls(
    github_config: dict[str, str], field: str, url: str
) -> None:
    with pytest.raises(ValidationError):
        GitHubSettings(_env_file=None, **(github_config | {field: url}))


def test_local_http_config_is_supported(github_config: dict[str, str]) -> None:
    settings = GitHubSettings(
        _env_file=None,
        **(
            github_config
            | {
                "redirect_uri": "http://localhost:8000/api/v1/auth/github/callback",
                "frontend_redirect_uri": "http://localhost:5173/auth/callback",
                "cookie_secure": False,
            }
        ),
    )
    assert settings.cookie_secure is False
    assert str(settings.frontend_redirect_uri) == "http://localhost:5173/auth/callback"


def test_env_overrides_dotenv_and_explicit_values_override_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, github_config: dict[str, str]
) -> None:
    env_file = tmp_path / "github.env"
    env_file.write_text(
        "".join(
            f"GITHUB_{key.upper()}={value}\n" for key, value in github_config.items()
        )
        + "GITHUB_COOKIE_SECURE=false\nUNRELATED_SETTING=ignored\n"
    )
    monkeypatch.setenv("GITHUB_CLIENT_ID", "environment-client")
    from_env = GitHubSettings(_env_file=env_file)
    assert from_env.client_id == "environment-client"
    assert from_env.cookie_secure is False
    assert from_env.client_secret.get_secret_value() == github_config["client_secret"]
    explicit = GitHubSettings(_env_file=env_file, client_id="explicit-client")
    assert explicit.client_id == "explicit-client"


def test_dependency_requires_config_and_caches_until_restart(
    monkeypatch: pytest.MonkeyPatch, github_config: dict[str, str]
) -> None:
    monkeypatch.setattr(
        "core.dependencies.GitHubSettings", lambda: GitHubSettings(_env_file=None)
    )
    with pytest.raises(ValidationError):
        get_github_settings()
    for field, value in github_config.items():
        monkeypatch.setenv(f"GITHUB_{field.upper()}", value)
    first = get_github_settings()
    monkeypatch.setenv("GITHUB_CLIENT_ID", "updated-client")
    assert get_github_settings() is first
    assert first.client_id == github_config["client_id"]
    get_github_settings.cache_clear()
    assert get_github_settings().client_id == "updated-client"
