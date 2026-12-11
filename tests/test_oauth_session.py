import json
import time
from base64 import b64decode, b64encode
from collections.abc import Iterator
from datetime import datetime, timedelta
from http.cookies import SimpleCookie
from unittest.mock import Mock

import pytest
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from itsdangerous import TimestampSigner
from pydantic import SecretStr, ValidationError

from api.oauth_session import consume_oauth_session, save_oauth_session
from core.config import AuthSettings, GitHubSettings, Settings
from core.dependencies import (
    GitHubSettingsDep,
    get_auth_settings,
    get_github_settings,
)
from main import create_app
from utils import oauth

API = "https://auth.example.test"
START = "/api/v1/auth/github/test/start"
FINISH = "/api/v1/auth/github/test/finish"
TOUCH = "/api/v1/auth/github/test/touch"


@pytest.fixture(autouse=True)
def isolated_settings(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    get_github_settings.cache_clear()
    get_auth_settings.cache_clear()
    monkeypatch.setattr(
        "core.dependencies.GitHubSettings", lambda: GitHubSettings(_env_file=None)
    )
    monkeypatch.setattr(
        "core.dependencies.AuthSettings", lambda: AuthSettings(_env_file=None)
    )
    yield
    get_github_settings.cache_clear()
    get_auth_settings.cache_clear()


def make_application() -> FastAPI:
    application = create_app(Settings(_env_file=None, app_debug=False))

    @application.get(START)
    async def start(request: Request, settings: GitHubSettingsDep) -> dict[str, str]:
        data = oauth.create_oauth_session(settings.state_ttl_seconds)
        save_oauth_session(request, data)
        return {
            "state": data.state.get_secret_value(),
            "challenge": oauth.create_pkce_challenge(
                data.code_verifier.get_secret_value()
            ),
        }

    @application.get(FINISH)
    async def finish(request: Request, state: str | None = None) -> JSONResponse:
        data = consume_oauth_session(request, state)
        return JSONResponse(
            {"valid": data is not None}, status_code=200 if data else 400
        )

    @application.get(TOUCH)
    async def touch(request: Request) -> dict[str, bool]:
        request.session["unrelated"] = "preserved"
        return {"ok": True}

    return application


def decode_session(cookie: str) -> dict:
    return json.loads(b64decode(cookie.split(".", 1)[0]))


def sign_session(payload: dict) -> str:
    key = get_github_settings().session_secret_key.get_secret_value()
    return TimestampSigner(key).sign(b64encode(json.dumps(payload).encode())).decode()


def test_cookie_round_trip_preserves_pkce_and_clears_finished_attempt() -> None:
    settings = get_github_settings()
    with TestClient(make_application(), base_url=API) as client:
        started = client.get(START)
        cookie = client.cookies.get(settings.cookie_name)
        payload = decode_session(cookie)["github_oauth"]
        assert payload["state"] == started.json()["state"]
        assert (
            oauth.create_pkce_challenge(payload["code_verifier"])
            == (started.json()["challenge"])
        )
        assert payload["code_verifier"] not in started.text
        parsed = SimpleCookie(started.headers["set-cookie"])[settings.cookie_name]
        assert parsed["httponly"]
        assert parsed["secure"]
        assert parsed["samesite"].lower() == "lax"
        assert parsed["path"] == settings.cookie_path
        assert parsed["max-age"] == "600"
        assert not parsed["domain"]

        finished = client.get(FINISH, params={"state": started.json()["state"]})
        assert finished.status_code == 200
        assert finished.json() == {"valid": True}
        assert client.cookies.get(settings.cookie_name) is None
        assert client.get(FINISH, params=started.json()).status_code == 400


@pytest.mark.parametrize("state", [None, "", "wrong-state", "несовпадение"])
def test_missing_or_wrong_state_removes_attempt(state: str | None) -> None:
    with TestClient(make_application(), base_url=API) as client:
        client.get(START)
        params = {} if state is None else {"state": state}
        assert client.get(FINISH, params=params).status_code == 400
        assert client.cookies.get(get_github_settings().cookie_name) is None


def test_callback_from_another_browser_is_rejected() -> None:
    application = make_application()
    with TestClient(application, base_url=API) as first:
        attempt = first.get(START).json()
    with TestClient(application, base_url=API) as other:
        assert other.get(FINISH, params={"state": attempt["state"]}).status_code == 400


def test_new_login_replaces_previous_attempt() -> None:
    with TestClient(make_application(), base_url=API) as client:
        old = client.get(START).json()
        current = client.get(START).json()
        assert old["state"] != current["state"]
        assert client.get(FINISH, params={"state": old["state"]}).status_code == 400


def test_tampering_with_cookie_is_rejected() -> None:
    settings = get_github_settings()
    with TestClient(make_application(), base_url=API) as first:
        state = first.get(START).json()["state"]
        cookie = first.cookies.get(settings.cookie_name)
    tampered = ("A" if cookie[0] != "A" else "B") + cookie[1:]
    with TestClient(make_application(), base_url=API) as client:
        response = client.get(
            FINISH,
            params={"state": state},
            headers={"Cookie": f"{settings.cookie_name}={tampered}"},
        )
        assert response.status_code == 400


@pytest.mark.parametrize(
    "data",
    [
        None,
        {},
        [],
        {"state": "expected"},
        {"state": "expected", "code_verifier": "v" * 43, "expires_at": "invalid"},
        {
            "state": "expected",
            "code_verifier": "short",
            "expires_at": "2026-12-11T12:00:00Z",
        },
    ],
)
def test_malformed_session_data_is_removed_without_errors_or_secret_logs(
    data: object, caplog: pytest.LogCaptureFixture
) -> None:
    cookie = sign_session({"github_oauth": data, "unrelated": "preserved"})
    settings = get_github_settings()
    with TestClient(make_application(), base_url=API) as client:
        response = client.get(
            FINISH,
            params={"state": "expected"},
            headers={"Cookie": f"{settings.cookie_name}={cookie}"},
        )
        assert response.status_code == 400
        assert decode_session(client.cookies.get(settings.cookie_name)) == {
            "unrelated": "preserved"
        }
    assert cookie not in caplog.text
    assert settings.session_secret_key.get_secret_value() not in caplog.text


def test_absolute_deadline_is_not_extended_by_session_cookie_rewrite(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = get_github_settings()
    with TestClient(make_application(), base_url=API) as client:
        state = client.get(START).json()["state"]
        original = decode_session(client.cookies.get(settings.cookie_name))[
            "github_oauth"
        ]
        client.get(TOUCH)
        rewritten = decode_session(client.cookies.get(settings.cookie_name))
        assert rewritten["github_oauth"]["expires_at"] == original["expires_at"]
        deadline = datetime.fromisoformat(original["expires_at"])
        monkeypatch.setattr(
            oauth,
            "datetime",
            Mock(now=Mock(return_value=deadline + timedelta(seconds=1))),
        )
        response = client.get(FINISH, params={"state": state})
        assert response.status_code == 400
        assert decode_session(client.cookies.get(settings.cookie_name)) == {
            "unrelated": "preserved"
        }


def test_expired_cookie_signature_is_rejected_even_with_future_payload_deadline() -> (
    None
):
    settings = get_github_settings()

    class OldSigner(TimestampSigner):
        def get_timestamp(self) -> int:
            return int(time.time()) - settings.state_ttl_seconds - 1

    data = oauth.create_oauth_session(600)
    request = Request({"type": "http", "session": {}})
    save_oauth_session(request, data)
    payload = b64encode(json.dumps(request.session).encode())
    cookie = OldSigner(settings.session_secret_key.get_secret_value()).sign(payload)
    with TestClient(make_application(), base_url=API) as client:
        response = client.get(
            FINISH,
            params={"state": data.state.get_secret_value()},
            headers={"Cookie": f"{settings.cookie_name}={cookie.decode()}"},
        )
        assert response.status_code == 400


@pytest.mark.parametrize("same_key", [True, False])
def test_cookie_survives_new_application_only_with_same_signing_key(
    same_key: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = get_github_settings()
    with TestClient(make_application(), base_url=API) as first:
        state = first.get(START).json()["state"]
        cookie = first.cookies.get(settings.cookie_name)
    get_github_settings.cache_clear()
    if not same_key:
        other_settings = settings.model_copy(
            update={
                "session_secret_key": SecretStr("another-example-signing-key-for-tests")
            }
        )
        monkeypatch.setattr("core.dependencies.GitHubSettings", lambda: other_settings)
    with TestClient(make_application(), base_url=API) as restarted:
        response = restarted.get(
            FINISH,
            params={"state": state},
            headers={"Cookie": f"{settings.cookie_name}={cookie}"},
        )
        assert response.status_code == (200 if same_key else 400)


def test_copied_cookie_can_be_replayed_as_documented() -> None:
    settings = get_github_settings()
    with TestClient(make_application(), base_url=API) as client:
        state = client.get(START).json()["state"]
        cookie = client.cookies.get(settings.cookie_name)
        assert client.get(FINISH, params={"state": state}).status_code == 200
        assert client.cookies.get(settings.cookie_name) is None
        response = client.get(
            FINISH,
            params={"state": state},
            headers={"Cookie": f"{settings.cookie_name}={cookie}"},
        )
        assert response.status_code == 200


def test_oauth_cookie_does_not_replace_refresh_cookie_or_appear_on_health() -> None:
    settings = get_github_settings()
    with TestClient(make_application(), base_url=API) as client:
        client.cookies.set(
            "refresh_token", "example-refresh-value", domain="auth.example.test"
        )
        state = client.get(START).json()["state"]
        health = client.get("/health")
        assert health.status_code == 200
        assert settings.cookie_name not in health.request.headers.get("cookie", "")
        assert "set-cookie" not in health.headers
        assert client.get(FINISH, params={"state": state}).status_code == 200
        assert client.cookies.get("refresh_token") == "example-refresh-value"


def test_http_development_can_disable_secure_cookie(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GITHUB_COOKIE_SECURE", "false")
    with TestClient(make_application(), base_url="http://auth.example.test") as client:
        started = client.get(START)
        parsed = SimpleCookie(started.headers["set-cookie"])[
            get_github_settings().cookie_name
        ]
        assert not parsed["secure"]
        assert parsed["httponly"]
        assert (
            client.get(FINISH, params={"state": started.json()["state"]}).status_code
            == 200
        )


def test_missing_github_configuration_prevents_application_creation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("GITHUB_SESSION_SECRET_KEY")
    with pytest.raises(ValidationError):
        make_application()


def test_refresh_and_oauth_cookies_must_have_distinct_names(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GITHUB_COOKIE_NAME", "refresh_token")
    with pytest.raises(ValueError, match="must have different names"):
        make_application()


def test_signing_key_is_masked_in_middleware_configuration() -> None:
    application = make_application()
    secret = get_github_settings().session_secret_key.get_secret_value()
    assert secret not in repr(application.user_middleware)
