import time
from types import SimpleNamespace
from unittest.mock import AsyncMock
from urllib.parse import parse_qs, urlparse

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from httpx2 import MockTransport, ReadTimeout, Response
from itsdangerous import TimestampSigner
from pydantic import SecretStr
from sqlalchemy.exc import SQLAlchemyError

from core.config import Settings
from core.dependencies import (
    get_auth_service,
    get_github_oauth,
    get_github_settings,
)
from main import create_app

API = "https://auth.example.test"
LOGIN = "/api/v1/auth/github/login"
CALLBACK = "/api/v1/auth/github/callback"


@pytest.fixture
def service() -> SimpleNamespace:
    return SimpleNamespace(
        constructed=0,
        login_with_github=AsyncMock(return_value=SecretStr("example-refresh-token")),
    )


@pytest.fixture
def provider() -> SimpleNamespace:
    return SimpleNamespace(mode="ok", requests=[])


@pytest.fixture
def application(
    registration_app: FastAPI, service: SimpleNamespace, provider: SimpleNamespace
) -> FastAPI:
    def provide_service() -> SimpleNamespace:
        service.constructed += 1
        return service

    def provide_github():
        client = get_github_oauth(get_github_settings())

        def respond(request):
            provider.requests.append(request)
            if provider.mode == "timeout":
                raise ReadTimeout("private-provider-details")
            if request.method == "POST":
                if provider.mode == "bad-code":
                    return Response(
                        200,
                        json={
                            "error": "bad_verification_code",
                            "error_description": "private-provider-details",
                        },
                    )
                if provider.mode == "rate-limit":
                    return Response(429, json={"message": "private-provider-details"})
                return Response(
                    200,
                    json={
                        "access_token": "example-provider-token",
                        "token_type": "bearer",
                    },
                )
            if provider.mode == "bad-profile":
                return Response(200, json={"id": "invalid", "login": "Alice"})
            return Response(200, json={"id": 123, "login": "Alice"})

        client.client_kwargs["transport"] = MockTransport(respond)
        return client

    registration_app.dependency_overrides[get_auth_service] = provide_service
    registration_app.dependency_overrides[get_github_oauth] = provide_github
    return registration_app


def begin(client: TestClient) -> str:
    response = client.get(LOGIN)
    assert response.status_code == 302
    return parse_qs(urlparse(response.headers["location"]).query)["state"][0]


def assert_redirect_error(response: Response, reason: str) -> None:
    target = str(get_github_settings().frontend_redirect_uri)
    assert response.status_code == 303
    assert response.headers["location"] == f"{target}?oauth_error={reason}"
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["referrer-policy"] == "no-referrer"
    assert response.text == ""
    assert "refresh_token" not in response.headers.get("set-cookie", "")


def test_callback_sets_refresh_cookie_and_redirects_without_tokens(
    application: FastAPI, service: SimpleNamespace, provider: SimpleNamespace
) -> None:
    with TestClient(application, base_url=API, follow_redirects=False) as client:
        state = begin(client)
        response = client.get(CALLBACK, params={"state": state, "code": "example-code"})
        assert response.status_code == 303
        assert response.headers["location"] == str(
            get_github_settings().frontend_redirect_uri
        )
        assert response.headers["cache-control"] == "no-store"
        assert response.headers["referrer-policy"] == "no-referrer"
        assert response.text == ""
        assert client.cookies.get("refresh_token") == "example-refresh-token"
        assert client.cookies.get(get_github_settings().cookie_name) is None
        assert len(provider.requests) == 2
        service.login_with_github.assert_awaited_once()
        profile = service.login_with_github.call_args.args[0]
        assert profile.model_dump() == {"id": 123, "login": "Alice"}
        repeated = client.get(CALLBACK, params={"state": state, "code": "example-code"})
        assert_redirect_error(repeated, "invalid_state")
        assert service.login_with_github.await_count == 1


@pytest.mark.parametrize(
    ("pairs", "reason"),
    [
        ([("code", "example-code")], "invalid_state"),
        ([("state", "wrong-state"), ("code", "example-code")], "invalid_state"),
        (
            [("state", "$state"), ("state", "$state"), ("code", "example-code")],
            "invalid_state",
        ),
        ([("state", "$state")], "authentication_failed"),
        ([("state", "$state"), ("code", "")], "authentication_failed"),
        (
            [("state", "$state"), ("code", "first"), ("code", "second")],
            "authentication_failed",
        ),
        ([("state", "$state"), ("error", "access_denied")], "access_denied"),
        ([("state", "wrong-state"), ("error", "access_denied")], "invalid_state"),
        (
            [("state", "$state"), ("code", "example-code"), ("error", "access_denied")],
            "authentication_failed",
        ),
        (
            [
                ("state", "$state"),
                ("error", "private-provider-details"),
                ("error_description", "private-provider-details"),
            ],
            "authentication_failed",
        ),
        ([("state", "$state"), ("error", "")], "authentication_failed"),
    ],
)
def test_invalid_callback_or_cancellation_does_not_construct_service(
    application: FastAPI,
    service: SimpleNamespace,
    provider: SimpleNamespace,
    pairs: list[tuple[str, str]],
    reason: str,
) -> None:
    with TestClient(application, base_url=API, follow_redirects=False) as client:
        state = begin(client)
        query = [(key, state if value == "$state" else value) for key, value in pairs]
        response = client.get(CALLBACK, params=query)
        assert_redirect_error(response, reason)
        if (
            any(key == "state" and value == "$state" for key, value in pairs)
            and sum(key == "state" for key, value in pairs) == 1
        ):
            assert client.cookies.get(get_github_settings().cookie_name) is None
    assert provider.requests == []
    assert service.constructed == 0
    service.login_with_github.assert_not_awaited()


@pytest.mark.parametrize("tamper", [False, True])
def test_callback_requires_cookie_from_starting_browser(
    application: FastAPI, service: SimpleNamespace, tamper: bool
) -> None:
    with TestClient(application, base_url=API, follow_redirects=False) as first:
        state = begin(first)
        cookie = first.cookies.get(get_github_settings().cookie_name)
    headers = (
        {"Cookie": f"{get_github_settings().cookie_name}=broken.{cookie}"}
        if tamper
        else {}
    )
    with TestClient(application, base_url=API, follow_redirects=False) as other:
        response = other.get(
            CALLBACK, params={"state": state, "code": "example-code"}, headers=headers
        )
    assert_redirect_error(response, "invalid_state")
    assert service.constructed == 0


def test_expired_cookie_rejects_public_callback_before_provider_or_service(
    application: FastAPI, service: SimpleNamespace, provider: SimpleNamespace
) -> None:
    settings = get_github_settings()
    with TestClient(application, base_url=API, follow_redirects=False) as first:
        state = begin(first)
        cookie = first.cookies.get(settings.cookie_name)

    class ExpiredSigner(TimestampSigner):
        def get_timestamp(self) -> int:
            return int(time.time()) - settings.state_ttl_seconds - 1

    expired = (
        ExpiredSigner(settings.session_secret_key.get_secret_value())
        .sign(cookie.rsplit(".", 2)[0].encode())
        .decode()
    )
    with TestClient(application, base_url=API, follow_redirects=False) as client:
        response = client.get(
            CALLBACK,
            params={"state": state, "code": "example-code"},
            headers={"Cookie": f"{settings.cookie_name}={expired}"},
        )
    assert_redirect_error(response, "invalid_state")
    assert provider.requests == []
    assert service.constructed == 0


@pytest.mark.parametrize("same_key", [True, False])
def test_public_callback_after_restart_requires_same_signing_key(
    application: FastAPI,
    service: SimpleNamespace,
    provider: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
    same_key: bool,
) -> None:
    settings = get_github_settings()
    with TestClient(application, base_url=API, follow_redirects=False) as first:
        state = begin(first)
        cookie = first.cookies.get(settings.cookie_name)
    if not same_key:
        monkeypatch.setenv(
            "GITHUB_SESSION_SECRET_KEY", "different-session-signing-key-for-tests-only"
        )
    get_github_settings.cache_clear()
    try:
        restarted = create_app(Settings(_env_file=None, app_debug=False))
        restarted.dependency_overrides.update(application.dependency_overrides)
        with TestClient(restarted, base_url=API, follow_redirects=False) as client:
            response = client.get(
                CALLBACK,
                params={"state": state, "code": "example-code"},
                headers={"Cookie": f"{settings.cookie_name}={cookie}"},
            )
            if same_key:
                assert response.status_code == 303
                assert response.headers["location"] == str(
                    settings.frontend_redirect_uri
                )
                assert client.cookies.get("refresh_token") == "example-refresh-token"
                assert client.cookies.get(settings.cookie_name) is None
                service.login_with_github.assert_awaited_once()
                assert len(provider.requests) == 2
            else:
                assert_redirect_error(response, "invalid_state")
                assert service.constructed == 0
                assert provider.requests == []
    finally:
        get_github_settings.cache_clear()


@pytest.mark.parametrize(
    ("mode", "reason"),
    [
        ("bad-code", "authentication_failed"),
        ("timeout", "provider_unavailable"),
        ("rate-limit", "provider_unavailable"),
        ("bad-profile", "provider_unavailable"),
    ],
)
def test_provider_failure_redirects_safely_without_local_session(
    application: FastAPI,
    service: SimpleNamespace,
    provider: SimpleNamespace,
    mode: str,
    reason: str,
) -> None:
    provider.mode = mode
    with TestClient(application, base_url=API, follow_redirects=False) as client:
        state = begin(client)
        response = client.get(
            CALLBACK,
            params={
                "state": state,
                "code": "example-code",
                "return_to": "https://other.test/",
            },
        )
        assert_redirect_error(response, reason)
        assert client.cookies.get(get_github_settings().cookie_name) is None
    assert service.constructed == 0


def test_database_error_keeps_existing_safe_500(
    application: FastAPI, service: SimpleNamespace
) -> None:
    service.login_with_github.side_effect = SQLAlchemyError("private-database-details")
    with TestClient(application, base_url=API, follow_redirects=False) as client:
        state = begin(client)
        response = client.get(CALLBACK, params={"state": state, "code": "example-code"})
        assert response.status_code == 500
        assert response.json() == {
            "code": "internal_error",
            "message": "Internal server error. Please try again later.",
        }
        assert "private-database-details" not in response.text
        assert client.cookies.get("refresh_token") is None


def test_callback_openapi_is_public_redirect(application: FastAPI) -> None:
    with TestClient(application) as client:
        operation = client.get("/openapi.json").json()["paths"][CALLBACK]["get"]
    assert "303" in operation["responses"]
    assert "200" not in operation["responses"]
    assert "content" not in operation["responses"]["303"]
    assert not operation.get("security")
