import json
import time
from base64 import b64decode
from collections.abc import Iterator
from http.cookies import SimpleCookie
from urllib.parse import parse_qs, urlparse

import pytest
from authlib.integrations.starlette_client import StarletteOAuth2App
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from httpx2 import MockTransport, Response
from itsdangerous import TimestampSigner
from pydantic import ValidationError
from starlette.responses import RedirectResponse

from core.config import AuthSettings, GitHubSettings, Settings
from core.dependencies import (
    GitHubOAuthDep,
    GitHubProfileDep,
    GitHubSettingsDep,
    get_auth_settings,
    get_github_oauth,
    get_github_settings,
)
from core.exceptions import GitHubError
from main import create_app
from schemas.github import GitHubOAuthError, GitHubProfile

API = "https://auth.example.test"
START = "/api/v1/auth/github/test/start"
FINISH = "/api/v1/auth/github/test/finish"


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

    def fake_provider() -> StarletteOAuth2App:
        client = get_github_oauth(get_github_settings())
        client.client_kwargs["transport"] = MockTransport(
            lambda request: (
                Response(
                    200,
                    json={
                        "access_token": "example-provider-token",
                        "token_type": "bearer",
                    },
                )
                if request.method == "POST"
                else Response(200, json={"id": 123, "login": "Alice"})
            )
        )
        return client

    application.dependency_overrides[get_github_oauth] = fake_provider

    @application.get(START)
    async def start(
        request: Request, client: GitHubOAuthDep, settings: GitHubSettingsDep
    ) -> RedirectResponse:
        return await client.authorize_redirect(request, str(settings.redirect_uri))

    @application.get(FINISH)
    async def finish(profile: GitHubProfileDep) -> GitHubProfile:
        return profile

    return application


def redirect_state(response: Response) -> str:
    return parse_qs(urlparse(response.headers["location"]).query)["state"][0]


def test_authlib_session_cookie_round_trip_and_normal_replay() -> None:
    settings = get_github_settings()
    with TestClient(make_application(), base_url=API, follow_redirects=False) as client:
        start = client.get(START)
        cookie = SimpleCookie(start.headers["set-cookie"])[settings.cookie_name]
        assert cookie["httponly"] and cookie["secure"]
        assert cookie["samesite"].lower() == "lax"
        assert cookie["path"] == settings.cookie_path
        assert cookie["max-age"] == "600"
        assert not cookie["domain"]
        state = redirect_state(start)
        body = json.loads(
            b64decode(client.cookies.get(settings.cookie_name).split(".")[0])
        )
        assert "code_verifier" in body[f"_state_github_{state}"]["data"]
        assert "example-provider-token" not in json.dumps(body)
        result = client.get(FINISH, params={"state": state, "code": "example-code"})
        assert result.status_code == 200
        assert result.json() == {"id": 123, "login": "Alice"}
        assert client.cookies.get(settings.cookie_name) is None
        repeated = client.get(FINISH, params={"state": state, "code": "example-code"})
        assert repeated.status_code == 400
        assert repeated.json()["code"] == "invalid_state"


def test_cookie_can_be_used_by_a_new_application_with_same_key() -> None:
    settings = get_github_settings()
    with TestClient(make_application(), base_url=API, follow_redirects=False) as first:
        state = redirect_state(first.get(START))
        cookie = first.cookies.get(settings.cookie_name)
    with TestClient(make_application(), base_url=API) as restarted:
        result = restarted.get(
            FINISH,
            params={"state": state, "code": "example-code"},
            headers={"Cookie": f"{settings.cookie_name}={cookie}"},
        )
        assert result.status_code == 200


@pytest.mark.parametrize("tamper", [False, True])
def test_missing_or_tampered_cookie_rejects_callback(tamper: bool) -> None:
    settings = get_github_settings()
    with TestClient(make_application(), base_url=API, follow_redirects=False) as first:
        state = redirect_state(first.get(START))
        cookie = first.cookies.get(settings.cookie_name)
    headers = {"Cookie": f"{settings.cookie_name}=broken.{cookie}"} if tamper else {}
    with TestClient(make_application(), base_url=API) as other:
        result = other.get(
            FINISH, params={"state": state, "code": "example-code"}, headers=headers
        )
        assert result.status_code == 400
        assert result.json()["code"] == "invalid_state"


def test_cookie_signature_ttl_is_enforced() -> None:
    settings = get_github_settings()
    with TestClient(make_application(), base_url=API, follow_redirects=False) as first:
        state = redirect_state(first.get(START))
        cookie = first.cookies.get(settings.cookie_name)

    class OldSigner(TimestampSigner):
        def get_timestamp(self) -> int:
            return int(time.time()) - settings.state_ttl_seconds - 1

    data = cookie.rsplit(".", 2)[0].encode()
    old_cookie = (
        OldSigner(settings.session_secret_key.get_secret_value()).sign(data).decode()
    )
    with TestClient(make_application(), base_url=API) as client:
        result = client.get(
            FINISH,
            params={"state": state, "code": "example-code"},
            headers={"Cookie": f"{settings.cookie_name}={old_cookie}"},
        )
        assert result.status_code == 400
        assert result.json()["code"] == "invalid_state"


def test_new_login_replaces_previous_state() -> None:
    with TestClient(make_application(), base_url=API, follow_redirects=False) as client:
        old = redirect_state(client.get(START))
        current = redirect_state(client.get(START))
        assert current != old
        assert (
            client.get(
                FINISH, params={"state": old, "code": "example-code"}
            ).status_code
            == 400
        )
        assert (
            client.get(
                FINISH, params={"state": current, "code": "example-code"}
            ).status_code
            == 200
        )


def test_copied_cookie_replay_remains_possible_with_stateless_storage() -> None:
    settings = get_github_settings()
    with TestClient(make_application(), base_url=API, follow_redirects=False) as client:
        state = redirect_state(client.get(START))
        cookie = client.cookies.get(settings.cookie_name)
        params = {"state": state, "code": "example-code"}
        assert client.get(FINISH, params=params).status_code == 200
        assert (
            client.get(
                FINISH,
                params=params,
                headers={"Cookie": f"{settings.cookie_name}={cookie}"},
            ).status_code
            == 200
        )


@pytest.mark.parametrize("secure", [True, False])
def test_cookie_secure_configuration_and_health_behavior(
    secure: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GITHUB_COOKIE_SECURE", str(secure).lower())
    api = API if secure else "http://auth.example.test"
    with TestClient(make_application(), base_url=api, follow_redirects=False) as client:
        start = client.get(START)
        cookie = SimpleCookie(start.headers["set-cookie"])[
            get_github_settings().cookie_name
        ]
        assert bool(cookie["secure"]) is secure
        health = client.get("/health")
        assert health.status_code == 200
        assert "set-cookie" not in health.headers
        assert get_github_settings().cookie_name not in health.request.headers.get(
            "cookie", ""
        )


@pytest.mark.parametrize(
    ("reason", "status", "message"),
    [
        (GitHubOAuthError.ACCESS_DENIED, 403, "GitHub sign-in was cancelled."),
        (
            GitHubOAuthError.INVALID_STATE,
            400,
            "Invalid or expired GitHub sign-in session. Please start again.",
        ),
        (GitHubOAuthError.AUTHENTICATION_FAILED, 400, "GitHub sign-in failed."),
        (
            GitHubOAuthError.PROVIDER_UNAVAILABLE,
            503,
            "GitHub is temporarily unavailable. Please try again later.",
        ),
    ],
)
def test_github_error_has_safe_english_handler(
    reason: GitHubOAuthError,
    status: int,
    message: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    application = make_application()

    @application.get("/test-provider-error")
    async def error() -> None:
        raise GitHubError("private-provider-details", reason=reason)

    with TestClient(application) as client:
        result = client.get("/test-provider-error")
    assert result.status_code == status
    assert result.json() == {"code": reason.value, "message": message}
    assert result.headers["cache-control"] == "no-store"
    assert "private-provider-details" not in result.text + caplog.text


def test_mandatory_github_config_and_distinct_cookie_names(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("GITHUB_SESSION_SECRET_KEY")
    with pytest.raises(ValidationError):
        make_application()
    monkeypatch.setenv(
        "GITHUB_SESSION_SECRET_KEY", "example-session-signing-key-for-tests-only"
    )
    monkeypatch.setenv("GITHUB_COOKIE_NAME", "refresh_token")
    with pytest.raises(ValueError, match="must have different names"):
        make_application()
