import pytest
from pydantic import ValidationError

from schemas.github import GitHubProfile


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
