import re
from datetime import UTC, datetime, timedelta
from unittest.mock import Mock

import pytest

from schemas.github import OAuthSessionData
from utils import oauth

NOW = datetime(2026, 12, 11, 12, tzinfo=UTC)


@pytest.fixture(autouse=True)
def fixed_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(oauth, "datetime", Mock(now=Mock(return_value=NOW)))


def test_each_attempt_has_independent_random_state_and_verifier() -> None:
    first = oauth.create_oauth_session(600)
    second = oauth.create_oauth_session(600)
    secrets = {
        first.state.get_secret_value(),
        first.code_verifier.get_secret_value(),
        second.state.get_secret_value(),
        second.code_verifier.get_secret_value(),
    }
    assert len(secrets) == 4
    assert all(re.fullmatch(r"[A-Za-z0-9_-]{43}", value) for value in secrets)
    assert first.expires_at == second.expires_at == NOW + timedelta(seconds=600)


def test_s256_matches_rfc7636_appendix_b() -> None:
    verifier = "dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk"
    assert oauth.create_pkce_challenge(verifier) == (
        "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM"
    )


@pytest.mark.parametrize("state", [None, "", "wrong-state", "несовпадение", "\ud800"])
def test_invalid_state_is_rejected_without_encoding_errors(state: str | None) -> None:
    assert not oauth.is_oauth_session_valid(oauth.create_oauth_session(600), state)


@pytest.mark.parametrize("remaining_seconds", [-1, 0, 1])
def test_expiry_boundary_is_checked_against_server_time(remaining_seconds: int) -> None:
    data = OAuthSessionData(
        state="expected-state",
        code_verifier="v" * 43,
        expires_at=NOW + timedelta(seconds=remaining_seconds),
    )
    assert oauth.is_oauth_session_valid(data, "expected-state") is (
        remaining_seconds > 0
    )


def test_expected_state_must_also_be_ascii() -> None:
    data = OAuthSessionData(
        state="повреждённые-данные",
        code_verifier="v" * 43,
        expires_at=NOW + timedelta(seconds=600),
    )
    assert not oauth.is_oauth_session_valid(data, "state")
