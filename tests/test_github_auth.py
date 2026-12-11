from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from pydantic import ValidationError

from core.config import AuthSettings
from schemas.auth import CredentialsRequest
from schemas.github import GitHubProfile
from services.auth import AuthService
from utils.tokens import hash_refresh_token


def fake_uow() -> SimpleNamespace:
    return SimpleNamespace(
        users=SimpleNamespace(
            get_or_create_by_github_user_id=AsyncMock(
                return_value=SimpleNamespace(id=uuid4())
            )
        ),
        refresh_tokens=SimpleNamespace(create=AsyncMock()),
        commit=AsyncMock(),
    )


@pytest.mark.anyio
async def test_github_login_uses_id_and_creates_only_refresh_token(
    registration_auth_settings: AuthSettings,
) -> None:
    uow = fake_uow()
    manager = SimpleNamespace(create_access_token=AsyncMock())
    before = datetime.now(UTC)
    refresh = await AuthService(
        uow, manager, registration_auth_settings
    ).login_with_github(GitHubProfile(id=1, login="ChangedName"))
    after = datetime.now(UTC)
    uow.users.get_or_create_by_github_user_id.assert_awaited_once_with(
        github_user_id=1, username="github:1"
    )
    saved = uow.refresh_tokens.create.call_args.kwargs
    assert saved["user_id"] == uow.users.get_or_create_by_github_user_id.return_value.id
    assert saved["token_hash"] == hash_refresh_token(refresh.get_secret_value())
    assert saved["token_hash"] != refresh.get_secret_value()
    assert (
        before + timedelta(days=7) <= saved["expires_at"] <= after + timedelta(days=7)
    )
    assert refresh.get_secret_value() not in repr(refresh)
    manager.create_access_token.assert_not_awaited()
    uow.commit.assert_awaited_once()


@pytest.mark.anyio
@pytest.mark.parametrize("failure", ["user", "refresh", "commit"])
async def test_failed_github_login_does_not_commit_early(
    failure: str, registration_auth_settings: AuthSettings
) -> None:
    uow = fake_uow()
    manager = SimpleNamespace(create_access_token=AsyncMock())
    target = {
        "user": uow.users.get_or_create_by_github_user_id,
        "refresh": uow.refresh_tokens.create,
        "commit": uow.commit,
    }[failure]
    target.side_effect = RuntimeError("example-failure")
    with pytest.raises(RuntimeError):
        await AuthService(uow, manager, registration_auth_settings).login_with_github(
            GitHubProfile(id=123, login="Alice")
        )
    assert uow.commit.await_count == (1 if failure == "commit" else 0)
    manager.create_access_token.assert_not_awaited()


@pytest.mark.parametrize("username", ["github:1", "github:12345", "GITHUB:12345"])
def test_password_registration_cannot_claim_github_namespace(username: str) -> None:
    with pytest.raises(ValidationError):
        CredentialsRequest(
            username=username, password="example-password-for-registration"
        )
