from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from schemas.github import GitHubProfile, OAuthSessionData


def test_session_secrets_are_masked_and_must_be_explicitly_extracted() -> None:
    state = "example-state-value"
    verifier = "example-pkce-verifier-for-this-test-only-12345"
    data = OAuthSessionData(
        state=state,
        code_verifier=verifier,
        expires_at="2026-12-11T12:00:00Z",
    )
    assert data.state.get_secret_value() == state
    assert data.code_verifier.get_secret_value() == verifier
    assert data.expires_at == datetime(2026, 12, 11, 12, tzinfo=UTC)
    for secret in (state, verifier):
        assert secret not in repr(data)
        assert secret not in data.model_dump_json()


@pytest.mark.parametrize(
    "changes",
    [
        {"state": ""},
        {"state": "s" * 129},
        {"code_verifier": "v" * 42},
        {"code_verifier": "v" * 129},
        {"code_verifier": "v" * 42 + "/"},
        {"code_verifier": "v" * 42 + "="},
        {"code_verifier": "v" * 42 + " "},
        {"code_verifier": "v" * 42 + "я"},
        {"expires_at": "2026-12-11T12:00:00"},
        {"unexpected": "value"},
    ],
)
def test_corrupt_session_data_is_rejected_without_exposing_input(changes: dict) -> None:
    data = {
        "state": "example-state-value",
        "code_verifier": "v" * 43,
        "expires_at": "2026-12-11T12:00:00Z",
    }
    with pytest.raises(ValidationError) as caught:
        OAuthSessionData.model_validate(data | changes)
    assert "input_value" not in str(caught.value)
    assert data["state"] not in str(caught.value)
    assert data["code_verifier"] not in str(caught.value)


@pytest.mark.parametrize("verifier", ["v" * 43, "v" * 124 + "._~-"])
def test_pkce_accepts_rfc_lengths_and_unreserved_characters(verifier: str) -> None:
    data = OAuthSessionData(
        state="example-state",
        code_verifier=verifier,
        expires_at="2026-12-11T12:00:00Z",
    )
    assert data.code_verifier.get_secret_value() == verifier


def test_only_github_identity_is_kept_from_provider_profile() -> None:
    profile = GitHubProfile.model_validate(
        {
            "id": 123,
            "login": "A",
            "email": "ignored@example.test",
            "name": "Ignored Display Name",
            "avatar_url": "https://example.test/avatar",
        }
    )
    assert profile.model_dump() == {"id": 123, "login": "A"}


@pytest.mark.parametrize("value", [0, -1, True, "123", 1.5, 2**63, None])
def test_github_id_must_be_an_integer_that_fits_postgresql(value: object) -> None:
    with pytest.raises(ValidationError):
        GitHubProfile.model_validate({"id": value, "login": "alice"})


@pytest.mark.parametrize("login", ["", "a" * 65, None, 123])
def test_github_profile_requires_login(login: object) -> None:
    with pytest.raises(ValidationError):
        GitHubProfile.model_validate({"id": 123, "login": login})
