from collections.abc import Iterator
from http.cookies import SimpleCookie

import pytest
from fastapi import FastAPI, Request, Response
from fastapi.testclient import TestClient
from pydantic import ValidationError

from api.auth import router as auth_router
from api.cookies import delete_refresh_cookie, set_refresh_cookie
from core.config import AuthSettings, Settings
from core.dependencies import AuthSettingsDep, get_auth_settings
from main import create_app

FRONTEND = "https://app.example.test"
API = "https://auth.example.test"
HEADERS = {"Origin": FRONTEND, "X-CSRF-Protection": "1"}


@pytest.fixture
def auth_settings() -> AuthSettings:
    return AuthSettings(
        _env_file=None,
        refresh_token_ttl_seconds=604800,
        cookie_name="refresh_token",
        cookie_path="/api/v1/auth",
        cookie_secure=True,
        cookie_samesite="lax",
        allowed_origins=[FRONTEND],
    )


@pytest.fixture
def auth_settings_provider(
    monkeypatch: pytest.MonkeyPatch, auth_settings: AuthSettings
) -> Iterator[None]:
    get_auth_settings.cache_clear()
    monkeypatch.setattr("core.dependencies.AuthSettings", lambda: auth_settings)
    try:
        yield
    finally:
        get_auth_settings.cache_clear()


@pytest.fixture
def application(
    monkeypatch: pytest.MonkeyPatch, auth_settings_provider: None
) -> FastAPI:
    monkeypatch.setattr(auth_router, "routes", list(auth_router.routes))
    calls = []

    @auth_router.post("/cookie-probe")
    async def set_cookie_probe(
        request: Request, response: Response, settings: AuthSettingsDep
    ) -> dict[str, bool]:
        calls.append("set")
        body = await request.json()
        set_refresh_cookie(response, body["token"], settings)
        return {"ok": True}

    @auth_router.post("/clear-probe", status_code=204)
    async def clear_cookie_probe(settings: AuthSettingsDep) -> Response:
        calls.append("clear")
        response = Response(status_code=204)
        delete_refresh_cookie(response, settings)
        return response

    @auth_router.get("/read-probe")
    async def read_probe() -> dict[str, bool]:
        return {"ok": True}

    app = create_app(Settings(_env_file=None, app_debug=False))
    app.state.probe_calls = calls

    @app.get("/unexpected-probe")
    async def unexpected_probe() -> None:
        raise RuntimeError("private-error-details")

    return app


def test_allowed_request_sets_host_only_httponly_cookie_and_replaces_it(
    application: FastAPI,
) -> None:
    with TestClient(application, base_url=API) as client:
        first = client.post(
            "/api/v1/auth/cookie-probe", headers=HEADERS, json={"token": "first-token"}
        )
        second = client.post(
            "/api/v1/auth/cookie-probe", headers=HEADERS, json={"token": "second-token"}
        )
        assert client.cookies.get("refresh_token") == "second-token"
    assert first.status_code == second.status_code == 200
    assert second.json() == {"ok": True}
    assert "second-token" not in second.text
    cookie = SimpleCookie(second.headers["set-cookie"])["refresh_token"]
    assert cookie["httponly"] and cookie["secure"]
    assert cookie["samesite"] == "lax"
    assert cookie["path"] == "/api/v1/auth"
    assert cookie["max-age"] == "604800"
    assert not cookie["domain"]
    assert second.headers["cache-control"] == "no-store"
    assert second.headers["access-control-allow-origin"] == FRONTEND
    assert second.headers["access-control-allow-credentials"] == "true"


def test_cookie_deletion_uses_same_path_and_removes_browser_cookie(
    application: FastAPI,
) -> None:
    with TestClient(application, base_url=API) as client:
        client.post(
            "/api/v1/auth/cookie-probe", headers=HEADERS, json={"token": "token"}
        )
        response = client.post("/api/v1/auth/clear-probe", headers=HEADERS)
        assert client.cookies.get("refresh_token") is None
    assert response.status_code == 204 and response.content == b""
    cookie = SimpleCookie(response.headers["set-cookie"])["refresh_token"]
    assert cookie["max-age"] == "0" and cookie["expires"]
    assert cookie["path"] == "/api/v1/auth" and not cookie["domain"]
    assert cookie["httponly"] and cookie["secure"]
    assert response.headers["cache-control"] == "no-store"


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"Origin": FRONTEND},
        {"X-CSRF-Protection": "1"},
        {"Origin": "null", "X-CSRF-Protection": "1"},
        {"Origin": "https://evil.example.test", "X-CSRF-Protection": "1"},
        {"Origin": FRONTEND + ".evil.test", "X-CSRF-Protection": "1"},
        {"Origin": FRONTEND + "/path", "X-CSRF-Protection": "1"},
        {"Origin": FRONTEND, "X-CSRF-Protection": ""},
        {"Origin": FRONTEND, "X-CSRF-Protection": "true"},
        [
            ("Origin", FRONTEND),
            ("Origin", "https://evil.example.test"),
            ("X-CSRF-Protection", "1"),
        ],
        [("Origin", FRONTEND), ("X-CSRF-Protection", "1"), ("X-CSRF-Protection", "1")],
    ],
)
def test_csrf_rejects_request_before_endpoint_execution(
    application: FastAPI, headers: dict | list
) -> None:
    with TestClient(application, base_url=API) as client:
        response = client.post(
            "/api/v1/auth/cookie-probe",
            headers=headers,
            json={"token": "private-token"},
        )
    assert response.status_code == 403
    assert response.json() == {
        "code": "csrf_failed",
        "message": "CSRF verification failed.",
    }
    assert "private-token" not in response.text
    assert "set-cookie" not in response.headers
    assert application.state.probe_calls == []


def test_csrf_does_not_accept_form_post_without_custom_header(
    application: FastAPI,
) -> None:
    with TestClient(application, base_url=API) as client:
        response = client.post(
            "/api/v1/auth/cookie-probe",
            headers={"Origin": FRONTEND},
            data={"token": "token"},
        )
    assert response.status_code == 403
    assert application.state.probe_calls == []


def test_preflight_is_allowed_without_cookie_or_csrf_header_value(
    application: FastAPI,
) -> None:
    with TestClient(application) as client:
        response = client.options(
            "/api/v1/auth/cookie-probe",
            headers={
                "Origin": FRONTEND,
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "content-type,x-csrf-protection",
            },
        )
    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == FRONTEND
    assert response.headers["access-control-allow-credentials"] == "true"
    assert (
        "x-csrf-protection" in response.headers["access-control-allow-headers"].lower()
    )
    assert application.state.probe_calls == []


@pytest.mark.parametrize(
    "override",
    [
        {"Origin": "https://evil.example.test"},
        {"Access-Control-Request-Method": "PUT"},
        {"Access-Control-Request-Headers": "x-unapproved-header"},
    ],
)
def test_preflight_rejection_keeps_json_error_contract(
    application: FastAPI, override: dict
) -> None:
    headers = {"Origin": FRONTEND, "Access-Control-Request-Method": "POST", **override}
    with TestClient(application) as client:
        response = client.options("/api/v1/auth/cookie-probe", headers=headers)
    assert response.status_code == 400
    assert response.json() == {
        "code": "cors_rejected",
        "message": "CORS preflight request was rejected.",
    }
    assert int(response.headers["content-length"]) == len(response.content)
    if override.get("Origin"):
        assert "access-control-allow-origin" not in response.headers
    assert application.state.probe_calls == []


def test_cors_headers_are_present_on_unexpected_500(application: FastAPI) -> None:
    with TestClient(application, raise_server_exceptions=False) as client:
        response = client.get("/unexpected-probe", headers={"Origin": FRONTEND})
    assert response.status_code == 500
    assert response.json()["code"] == "internal_error"
    assert "private-error-details" not in response.text
    assert response.headers["access-control-allow-origin"] == FRONTEND
    assert response.headers["access-control-allow-credentials"] == "true"


def test_csrf_error_remains_readable_from_allowed_frontend(
    application: FastAPI,
) -> None:
    with TestClient(application) as client:
        response = client.post("/api/v1/auth/clear-probe", headers={"Origin": FRONTEND})
    assert response.status_code == 403
    assert response.headers["access-control-allow-origin"] == FRONTEND


def test_get_and_health_do_not_require_csrf(application: FastAPI) -> None:
    with TestClient(application) as client:
        assert client.get("/api/v1/auth/read-probe").status_code == 200
        assert client.get("/health").status_code == 200


def test_empty_origins_deny_session_changes(
    application: FastAPI, auth_settings: AuthSettings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "core.dependencies.AuthSettings",
        lambda: auth_settings.model_copy(update={"allowed_origins": []}),
    )
    get_auth_settings.cache_clear()
    other = create_app(Settings(_env_file=None))
    with TestClient(other) as client:
        response = client.options(
            "/health",
            headers={"Origin": FRONTEND, "Access-Control-Request-Method": "GET"},
        )
        denied = client.post(
            "/api/v1/auth/cookie-probe", headers=HEADERS, json={"token": "token"}
        )
    assert response.status_code == 400
    assert denied.status_code == 403
    assert "access-control-allow-origin" not in response.headers


def test_settings_are_required_and_not_stored_in_application_state(
    application: FastAPI, auth_settings: AuthSettings
) -> None:
    assert get_auth_settings() is auth_settings
    assert not hasattr(application.state, "auth_settings")
    assert not hasattr(application.state, "settings")


def test_invalid_auth_settings_prevent_application_creation(
    monkeypatch: pytest.MonkeyPatch, auth_settings_provider: None
) -> None:
    def invalid_settings() -> AuthSettings:
        return AuthSettings(_env_file=None, cookie_samesite="none", cookie_secure=False)

    monkeypatch.setattr("core.dependencies.AuthSettings", invalid_settings)
    get_auth_settings.cache_clear()
    with pytest.raises(ValidationError):
        create_app(Settings(_env_file=None))


@pytest.mark.parametrize("secure", [False, True])
def test_cookie_helpers_use_configured_flags(
    secure: bool, auth_settings: AuthSettings
) -> None:
    settings = auth_settings.model_copy(
        update={
            "cookie_name": "other_refresh",
            "cookie_path": "/other-auth",
            "cookie_secure": secure,
            "cookie_samesite": "strict",
            "refresh_token_ttl_seconds": 60,
        }
    )
    response = Response()
    set_refresh_cookie(response, "token", settings)
    cookie = SimpleCookie(response.headers["set-cookie"])["other_refresh"]
    assert bool(cookie["secure"]) is secure
    assert cookie["httponly"] and cookie["samesite"] == "strict"
    assert cookie["path"] == "/other-auth" and cookie["max-age"] == "60"
    deleted = Response()
    delete_refresh_cookie(deleted, settings)
    assert (
        SimpleCookie(deleted.headers["set-cookie"])["other_refresh"]["path"]
        == "/other-auth"
    )


def test_auth_openapi_describes_header_and_csrf_response(application: FastAPI) -> None:
    operation = application.openapi()["paths"]["/api/v1/auth/cookie-probe"]["post"]
    assert any(
        p["name"] == "X-CSRF-Protection" and p["in"] == "header"
        for p in operation["parameters"]
    )
    assert operation["responses"]["403"]["content"]["application/json"]["schema"] == {
        "$ref": "#/components/schemas/ErrorResponse"
    }
