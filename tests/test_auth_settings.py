import os
from pathlib import Path

import pytest
from pydantic import ValidationError

from core.config import AuthSettings, JWTSettings


@pytest.fixture(autouse=True)
def clear_auth_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in tuple(os.environ):
        if name.startswith(("JWT_", "AUTH_")):
            monkeypatch.delenv(name)


@pytest.fixture
def keys() -> dict[str, str]:
    return {
        "private_key": "private-key-placeholder",
        "public_key": "public-key-placeholder",
    }


def test_jwt_settings_require_keys() -> None:
    with pytest.raises(ValidationError):
        JWTSettings(_env_file=None)


def test_jwt_settings_keep_private_key_hidden(keys: dict[str, str]) -> None:
    settings = JWTSettings(_env_file=None, **keys)
    assert settings.algorithm == "RS256"
    assert settings.access_token_ttl_seconds == 900
    assert settings.issuer == "url-shortener-auth"
    assert settings.audience == "url-shortener-api"
    assert "private-key-placeholder" not in repr(settings)
    assert "private-key-placeholder" not in settings.model_dump_json()
    assert settings.private_key.get_secret_value() == keys["private_key"]
    assert settings.public_key == keys["public_key"]


@pytest.mark.parametrize(
    "fields",
    [
        {"algorithm": "HS256"},
        {"issuer": ""},
        {"audience": ""},
        {"access_token_ttl_seconds": 0},
        {"private_key": ""},
        {"public_key": ""},
    ],
)
def test_invalid_jwt_settings_are_rejected(keys: dict[str, str], fields: dict) -> None:
    with pytest.raises(ValidationError) as caught:
        JWTSettings(_env_file=None, **(keys | fields))
    assert keys["private_key"] not in str(caught.value)


def test_cookie_defaults_and_refresh_lifetime() -> None:
    settings = AuthSettings(_env_file=None)
    assert settings.refresh_token_ttl_seconds == 7 * 24 * 60 * 60
    assert settings.cookie_secure is True
    assert settings.cookie_samesite == "lax"
    assert settings.allowed_origins == []


@pytest.mark.parametrize(
    "fields",
    [
        {"refresh_token_ttl_seconds": 0},
        {"cookie_name": ""},
        {"cookie_name": "refresh; injected=value"},
        {"cookie_path": "auth"},
        {"cookie_path": "/auth\r\nHeader: value"},
        {"cookie_samesite": "invalid"},
        {"cookie_samesite": "none", "cookie_secure": False},
    ],
)
def test_invalid_cookie_settings_are_rejected(fields: dict) -> None:
    with pytest.raises(ValidationError):
        AuthSettings(_env_file=None, **fields)


def test_cross_site_cookie_requires_secure() -> None:
    settings = AuthSettings(_env_file=None, cookie_samesite="none", cookie_secure=True)
    assert settings.cookie_samesite == "none"


def test_origins_are_normalized_without_broadening_access() -> None:
    settings = AuthSettings(
        _env_file=None,
        allowed_origins=["http://localhost:5173/", "https://APP.example.com:443/"],
    )
    assert settings.allowed_origins == [
        "http://localhost:5173",
        "https://app.example.com",
    ]


@pytest.mark.parametrize(
    "origin",
    [
        "*",
        "null",
        "https://*.example.com",
        "ftp://example.com",
        "https://example.com/path",
        "https://example.com?",
        "https://example.com#",
        "https://user:password@example.com",
        "https://example.com:99999",
    ],
)
def test_origins_with_wildcards_credentials_or_non_origin_parts_are_rejected(
    origin: str,
) -> None:
    with pytest.raises(ValidationError):
        AuthSettings(_env_file=None, allowed_origins=[origin])


def test_dotenv_environment_and_explicit_auth_settings_precedence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text(
        'JWT_PRIVATE_KEY="from-file-private\\nsecond-line"\n'
        'JWT_PUBLIC_KEY="from-file-public\\nsecond-line"\n'
        "JWT_ISSUER=from-file\n"
        "AUTH_COOKIE_SECURE=false\n"
        'AUTH_ALLOWED_ORIGINS=["http://localhost:5173"]\n'
        "UNRELATED_SETTING=ignored\n"
    )
    monkeypatch.setenv("JWT_ISSUER", "from-environment")
    monkeypatch.setenv("JWT_PRIVATE_KEY", "from-environment-private\nsecond-line")
    monkeypatch.setenv("AUTH_ALLOWED_ORIGINS", '["http://localhost:3000"]')
    jwt_settings = JWTSettings(_env_file=env_file)
    assert jwt_settings.issuer == "from-environment"
    assert (
        jwt_settings.private_key.get_secret_value()
        == "from-environment-private\nsecond-line"
    )
    assert jwt_settings.public_key == "from-file-public\nsecond-line"
    explicit = JWTSettings(
        _env_file=env_file, issuer="explicit", private_key="explicit-private"
    )
    assert explicit.issuer == "explicit"
    assert explicit.private_key.get_secret_value() == "explicit-private"
    settings = AuthSettings(_env_file=env_file)
    assert settings.allowed_origins == ["http://localhost:3000"]
    assert settings.cookie_secure is False
    assert AuthSettings(_env_file=env_file, allowed_origins=[]).allowed_origins == []
