import hashlib
import json
from base64 import b64decode, urlsafe_b64encode
from collections.abc import Iterator
from http.cookies import SimpleCookie
from urllib.parse import parse_qs, urlparse

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from httpx2 import MockTransport

from core.config import AuthSettings, GitHubSettings, Settings
from core.dependencies import (
    get_auth_settings,
    get_database_settings,
    get_github_oauth,
    get_github_profile,
    get_github_settings,
    get_jwt_manager,
)
from main import create_app

API = "https://auth.example.test"
LOGIN = "/api/v1/auth/github/login"


@pytest.fixture
def application(monkeypatch: pytest.MonkeyPatch) -> Iterator[FastAPI]:
    get_auth_settings.cache_clear()
    get_github_settings.cache_clear()
    monkeypatch.setattr(
        "core.dependencies.AuthSettings", lambda: AuthSettings(_env_file=None)
    )
    monkeypatch.setattr(
        "core.dependencies.GitHubSettings", lambda: GitHubSettings(_env_file=None)
    )
    try:
        application = create_app(Settings(_env_file=None, app_debug=False))
        client = get_github_oauth(get_github_settings())
        client.client_kwargs["transport"] = MockTransport(
            lambda request: pytest.fail("Starting sign-in must not contact GitHub")
        )
        application.dependency_overrides[get_github_oauth] = lambda: client
        for dependency in (get_database_settings, get_jwt_manager, get_github_profile):
            application.dependency_overrides[dependency] = lambda: pytest.fail(
                "Starting sign-in must not access the database, JWT or profile"
            )
        yield application
    finally:
        get_auth_settings.cache_clear()
        get_github_settings.cache_clear()


def test_public_login_redirect_sets_bound_pkce_cookie(application: FastAPI) -> None:
    settings = get_github_settings()
    with TestClient(application, base_url=API, follow_redirects=False) as client:
        response = client.get(LOGIN)
    assert response.status_code == 302
    assert response.headers["cache-control"] == "no-store"
    target = urlparse(response.headers["location"])
    assert (target.scheme, target.netloc, target.path) == (
        "https",
        "github.com",
        "/login/oauth/authorize",
    )
    query = parse_qs(target.query)
    assert query["client_id"] == [settings.client_id]
    assert query["redirect_uri"] == [str(settings.redirect_uri)]
    assert query["response_type"] == ["code"]
    assert query["code_challenge_method"] == ["S256"]
    assert not query.get("scope")
    state = query["state"][0]
    cookie = SimpleCookie(response.headers["set-cookie"])[settings.cookie_name]
    assert cookie["httponly"] and cookie["secure"]
    assert cookie["samesite"].lower() == "lax"
    assert cookie["path"] == settings.cookie_path
    assert cookie["max-age"] == "600"
    assert not cookie["domain"]
    session = json.loads(b64decode(cookie.value.split(".")[0]))
    assert list(session) == [f"_state_github_{state}"]
    data = session[f"_state_github_{state}"]["data"]
    challenge = (
        urlsafe_b64encode(hashlib.sha256(data["code_verifier"].encode()).digest())
        .rstrip(b"=")
        .decode()
    )
    assert query["code_challenge"] == [challenge]
    for secret in (
        settings.client_secret.get_secret_value(),
        settings.session_secret_key.get_secret_value(),
    ):
        assert secret not in response.headers["location"] + json.dumps(session)
    assert data["code_verifier"] not in response.headers["location"]


def test_login_replaces_attempt_and_preserves_refresh_cookie(
    application: FastAPI,
) -> None:
    settings = get_github_settings()
    with TestClient(application, base_url=API, follow_redirects=False) as client:
        client.cookies.set(
            "refresh_token",
            "example-existing-refresh",
            domain="auth.example.test",
            path="/api/v1/auth",
        )
        first = client.get(LOGIN)
        second = client.get(LOGIN)
        first_state = parse_qs(urlparse(first.headers["location"]).query)["state"][0]
        second_state = parse_qs(urlparse(second.headers["location"]).query)["state"][0]
        assert first_state != second_state
        session = json.loads(
            b64decode(client.cookies.get(settings.cookie_name).split(".")[0])
        )
        assert list(session) == [f"_state_github_{second_state}"]
        assert client.cookies.get("refresh_token") == "example-existing-refresh"
        assert "refresh_token" not in SimpleCookie(second.headers["set-cookie"])


def test_query_cannot_override_oauth_configuration(application: FastAPI) -> None:
    settings = get_github_settings()
    with TestClient(application, base_url=API, follow_redirects=False) as client:
        response = client.get(
            LOGIN,
            params={
                "return_to": "https://other.test/",
                "redirect_uri": "https://other.test/callback",
                "client_id": "untrusted-client",
                "state": "untrusted-state",
                "scope": "repo user:email",
                "code_challenge_method": "plain",
            },
        )
    assert response.status_code == 302
    query = parse_qs(urlparse(response.headers["location"]).query)
    assert query["redirect_uri"] == [str(settings.redirect_uri)]
    assert query["client_id"] == [settings.client_id]
    assert query["state"] != ["untrusted-state"]
    assert query["code_challenge_method"] == ["S256"]
    assert "return_to" not in query
    assert not query.get("scope")


def test_openapi_describes_public_redirect_without_json_body(
    application: FastAPI,
) -> None:
    with TestClient(application) as client:
        operation = client.get("/openapi.json").json()["paths"][LOGIN]["get"]
    assert "302" in operation["responses"]
    assert "200" not in operation["responses"]
    assert "content" not in operation["responses"]["302"]
    assert "requestBody" not in operation
    assert not operation.get("security")
    assert not any(
        parameter.get("required") for parameter in operation.get("parameters", [])
    )
