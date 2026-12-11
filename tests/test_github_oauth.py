import hashlib
import logging
from base64 import urlsafe_b64encode
from urllib.parse import parse_qs, urlencode, urlparse

import pytest
from authlib.integrations.starlette_client import StarletteOAuth2App
from httpx2 import ConnectError, MockTransport, ReadTimeout, Request, Response
from starlette.requests import Request as StarletteRequest

from core.config import GitHubSettings
from core.dependencies import get_github_oauth, get_github_profile
from core.exceptions import GitHubError
from schemas.github import GitHubOAuthError

pytestmark = pytest.mark.anyio


@pytest.fixture
def settings() -> GitHubSettings:
    return GitHubSettings(_env_file=None)


@pytest.fixture
def github(settings: GitHubSettings) -> StarletteOAuth2App:
    return get_github_oauth(settings)


def callback_request(session: dict, **query: str) -> StarletteRequest:
    return StarletteRequest(
        {
            "type": "http",
            "method": "GET",
            "path": "/api/v1/auth/github/callback",
            "query_string": urlencode(query).encode(),
            "headers": [],
            "session": session,
        }
    )


async def begin(
    github: StarletteOAuth2App, settings: GitHubSettings, session: dict
) -> str:
    response = await github.authorize_redirect(
        callback_request(session), str(settings.redirect_uri)
    )
    return parse_qs(urlparse(response.headers["location"]).query)["state"][0]


async def test_authlib_builds_pkce_redirect_and_completes_exchange(
    github: StarletteOAuth2App,
    settings: GitHubSettings,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    requests: list[Request] = []

    async def provider(request: Request) -> Response:
        requests.append(request)
        if request.url.host == "github.com":
            return Response(
                200,
                json={"access_token": "example-provider-token", "token_type": "bearer"},
            )
        return Response(
            200, json={"id": 123, "login": "Alice", "email": "ignored@test"}
        )

    github.client_kwargs["transport"] = MockTransport(provider)
    session: dict = {}
    redirect = await github.authorize_redirect(
        callback_request(session), str(settings.redirect_uri)
    )
    query = parse_qs(urlparse(redirect.headers["location"]).query)
    state = query["state"][0]
    temporary = session[f"_state_github_{state}"]["data"]
    verifier = temporary["code_verifier"]
    challenge = (
        urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
        .rstrip(b"=")
        .decode()
    )
    assert redirect.status_code == 302
    assert query["code_challenge_method"] == ["S256"]
    assert query["code_challenge"] == [challenge]
    assert query["redirect_uri"] == [str(settings.redirect_uri)]
    assert not query.get("scope")
    assert settings.client_secret.get_secret_value() not in redirect.headers["location"]

    profile = await get_github_profile(
        callback_request(session, state=state, code="example-authorization-code"),
        github,
    )
    assert profile.model_dump() == {"id": 123, "login": "Alice"}
    assert session == {}
    assert len(requests) == 2
    exchange, identity = requests
    assert exchange.method == "POST"
    assert str(exchange.url) == "https://github.com/login/oauth/access_token"
    assert exchange.headers["accept"] == "application/json"
    form = parse_qs(exchange.content.decode())
    assert form["grant_type"] == ["authorization_code"]
    assert form["code"] == ["example-authorization-code"]
    assert form["code_verifier"] == [verifier]
    assert form["client_id"] == [settings.client_id]
    assert form["client_secret"] == [settings.client_secret.get_secret_value()]
    assert form["redirect_uri"] == [str(settings.redirect_uri)]
    assert "authorization" not in exchange.headers
    assert identity.method == "GET"
    assert str(identity.url) == "https://api.github.com/user"
    assert identity.headers["authorization"] == "Bearer example-provider-token"
    for secret in (
        "example-provider-token",
        "example-authorization-code",
        verifier,
        settings.client_secret.get_secret_value(),
    ):
        assert secret not in caplog.text


@pytest.mark.parametrize("state", [None, "wrong-state", "несовпадение"])
async def test_missing_or_wrong_state_does_not_contact_github(
    github: StarletteOAuth2App, settings: GitHubSettings, state: str | None
) -> None:
    def unexpected(request: Request) -> Response:
        pytest.fail("Invalid state must be rejected before an external request")

    github.client_kwargs["transport"] = MockTransport(unexpected)
    session: dict = {}
    await begin(github, settings, session)
    query = {"code": "example-code"}
    if state is not None:
        query["state"] = state
    with pytest.raises(GitHubError) as caught:
        await get_github_profile(callback_request(session, **query), github)
    assert caught.value.reason == GitHubOAuthError.INVALID_STATE


async def test_completed_attempt_cannot_be_reused_in_same_session(
    github: StarletteOAuth2App, settings: GitHubSettings
) -> None:
    def provider(request: Request) -> Response:
        return (
            Response(
                200, json={"access_token": "example-token", "token_type": "bearer"}
            )
            if request.method == "POST"
            else Response(200, json={"id": 123, "login": "Alice"})
        )

    github.client_kwargs["transport"] = MockTransport(provider)
    session: dict = {}
    state = await begin(github, settings, session)
    request = callback_request(session, state=state, code="example-code")
    await get_github_profile(request, github)
    with pytest.raises(GitHubError) as caught:
        await get_github_profile(request, github)
    assert caught.value.reason == GitHubOAuthError.INVALID_STATE


@pytest.mark.parametrize(
    ("stage", "status_code", "payload", "reason"),
    [
        (
            "token",
            200,
            {
                "error": "bad_verification_code",
                "error_description": "private-provider-details",
            },
            GitHubOAuthError.AUTHENTICATION_FAILED,
        ),
        (
            "token",
            400,
            {"error": "invalid_client"},
            GitHubOAuthError.PROVIDER_UNAVAILABLE,
        ),
        (
            "token",
            429,
            {"message": "rate limit"},
            GitHubOAuthError.PROVIDER_UNAVAILABLE,
        ),
        (
            "token",
            503,
            {"message": "private-provider-details"},
            GitHubOAuthError.PROVIDER_UNAVAILABLE,
        ),
        ("token", 200, {}, GitHubOAuthError.PROVIDER_UNAVAILABLE),
        ("token", 200, {"access_token": 123}, GitHubOAuthError.PROVIDER_UNAVAILABLE),
        ("token", 200, {"access_token": ""}, GitHubOAuthError.PROVIDER_UNAVAILABLE),
        ("token", 200, [], GitHubOAuthError.PROVIDER_UNAVAILABLE),
        ("token", 302, {}, GitHubOAuthError.PROVIDER_UNAVAILABLE),
        ("profile", 401, {}, GitHubOAuthError.AUTHENTICATION_FAILED),
        ("profile", 403, {}, GitHubOAuthError.PROVIDER_UNAVAILABLE),
        ("profile", 429, {}, GitHubOAuthError.PROVIDER_UNAVAILABLE),
        ("profile", 503, {}, GitHubOAuthError.PROVIDER_UNAVAILABLE),
        ("profile", 302, {}, GitHubOAuthError.PROVIDER_UNAVAILABLE),
        (
            "profile",
            200,
            {"id": "123", "login": "Alice"},
            GitHubOAuthError.PROVIDER_UNAVAILABLE,
        ),
        ("profile", 200, {"id": 123}, GitHubOAuthError.PROVIDER_UNAVAILABLE),
        ("profile", 200, [], GitHubOAuthError.PROVIDER_UNAVAILABLE),
    ],
)
async def test_provider_errors_are_safe_and_stop_the_flow(
    github: StarletteOAuth2App,
    settings: GitHubSettings,
    stage: str,
    status_code: int,
    payload: object,
    reason: GitHubOAuthError,
    caplog: pytest.LogCaptureFixture,
) -> None:
    calls = []

    def provider(request: Request) -> Response:
        current = "token" if request.method == "POST" else "profile"
        calls.append(current)
        if current == stage:
            return Response(
                status_code, json=payload, headers={"Location": "https://other.test/"}
            )
        return Response(
            200, json={"access_token": "example-provider-token", "token_type": "bearer"}
        )

    github.client_kwargs["transport"] = MockTransport(provider)
    session: dict = {}
    state = await begin(github, settings, session)
    with pytest.raises(GitHubError) as caught:
        await get_github_profile(
            callback_request(session, state=state, code="example-code"), github
        )
    assert caught.value.reason == reason
    assert caught.value.__context__ is None or caught.value.__suppress_context__
    assert "private-provider-details" not in str(caught.value)
    assert "private-provider-details" not in caplog.text
    assert session == {}
    assert calls == (["token"] if stage == "token" else ["token", "profile"])


@pytest.mark.parametrize("stage", ["token", "profile"])
@pytest.mark.parametrize("failure", [ReadTimeout, ConnectError])
async def test_network_failures_become_provider_unavailable(
    github: StarletteOAuth2App,
    settings: GitHubSettings,
    stage: str,
    failure: type[Exception],
) -> None:
    def provider(request: Request) -> Response:
        if (request.method == "POST") == (stage == "token"):
            raise failure("private-network-details")
        return Response(
            200, json={"access_token": "example-token", "token_type": "bearer"}
        )

    github.client_kwargs["transport"] = MockTransport(provider)
    session: dict = {}
    state = await begin(github, settings, session)
    with pytest.raises(GitHubError) as caught:
        await get_github_profile(
            callback_request(session, state=state, code="example-code"), github
        )
    assert caught.value.reason == GitHubOAuthError.PROVIDER_UNAVAILABLE
    assert "private-network-details" not in str(caught.value)


@pytest.mark.parametrize("stage", ["token", "profile"])
async def test_non_json_response_is_provider_unavailable(
    github: StarletteOAuth2App, settings: GitHubSettings, stage: str
) -> None:
    def provider(request: Request) -> Response:
        if (request.method == "POST") == (stage == "token"):
            return Response(200, text="<html>private-provider-details</html>")
        return Response(
            200, json={"access_token": "example-token", "token_type": "bearer"}
        )

    github.client_kwargs["transport"] = MockTransport(provider)
    session: dict = {}
    state = await begin(github, settings, session)
    with pytest.raises(GitHubError) as caught:
        await get_github_profile(
            callback_request(session, state=state, code="example-code"), github
        )
    assert caught.value.reason == GitHubOAuthError.PROVIDER_UNAVAILABLE


async def test_cancellation_uses_safe_error_code_without_provider_text(
    github: StarletteOAuth2App, settings: GitHubSettings
) -> None:
    session: dict = {}
    state = await begin(github, settings, session)
    with pytest.raises(GitHubError) as caught:
        await get_github_profile(
            callback_request(
                session,
                state=state,
                error="access_denied",
                error_description="private-provider-details",
            ),
            github,
        )
    assert caught.value.reason == GitHubOAuthError.ACCESS_DENIED
    assert "private-provider-details" not in str(caught.value)
