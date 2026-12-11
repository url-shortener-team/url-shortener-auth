import asyncio
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta

import pytest
from pydantic import SecretStr
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine

from core.config import AuthSettings, JWTSettings
from db.models.refresh_token import RefreshToken
from db.models.user import User
from db.repositories.refresh_tokens import RefreshTokenRepository
from db.repositories.users import UserRepository
from db.session import create_session_factory
from db.uow import UnitOfWork
from schemas.github import GitHubProfile
from services.auth import AuthService
from utils.tokens import JWTManager, hash_refresh_token

pytestmark = [pytest.mark.anyio, pytest.mark.postgres]
SignIn = Callable[[int, str], Awaitable[SecretStr]]


@pytest.fixture
def sign_in(
    postgres_engine: AsyncEngine,
    registration_auth_settings: AuthSettings,
    registration_jwt_settings: JWTSettings,
) -> SignIn:
    async def login(github_id: int, github_login: str) -> SecretStr:
        async with UnitOfWork(create_session_factory(postgres_engine)) as uow:
            return await AuthService(
                uow, JWTManager(registration_jwt_settings), registration_auth_settings
            ).login_with_github(GitHubProfile(id=github_id, login=github_login))

    return login


@pytest.mark.parametrize("github_id", [1, 12345, 2**63 - 1])
async def test_first_login_persists_passwordless_user_and_hashed_refresh(
    sign_in: SignIn, postgres_engine: AsyncEngine, github_id: int
) -> None:
    before = datetime.now(UTC)
    refresh = await sign_in(github_id, "Alice")
    after = datetime.now(UTC)
    async with create_session_factory(postgres_engine)() as session:
        user = (await session.scalars(select(User))).one()
        token = (await session.scalars(select(RefreshToken))).one()
        assert user.username == f"github:{github_id}"
        assert user.github_user_id == github_id
        assert user.password_hash is None
        assert token.user_id == user.id
        assert token.token_hash == hash_refresh_token(refresh.get_secret_value())
        assert token.token_hash != refresh.get_secret_value()
        assert token.revoked_at is None
        assert (
            before + timedelta(days=7) <= token.expires_at <= after + timedelta(days=7)
        )


async def test_repeated_login_ignores_changed_or_reused_github_login(
    sign_in: SignIn, postgres_engine: AsyncEngine
) -> None:
    first = await sign_in(123, "Alice")
    second = await sign_in(123, "Renamed")
    third = await sign_in(456, "Alice")
    assert (
        len(
            {
                first.get_secret_value(),
                second.get_secret_value(),
                third.get_secret_value(),
            }
        )
        == 3
    )
    async with create_session_factory(postgres_engine)() as session:
        users = (await session.scalars(select(User))).all()
        assert {user.username for user in users} == {"github:123", "github:456"}
        tokens = (await session.scalars(select(RefreshToken))).all()
        owner = {user.github_user_id: user.id for user in users}
        assert sum(token.user_id == owner[123] for token in tokens) == 2
        assert sum(token.user_id == owner[456] for token in tokens) == 1
        assert all(token.revoked_at is None for token in tokens)


async def test_existing_account_keeps_identity_username_and_password(
    sign_in: SignIn, postgres_engine: AsyncEngine
) -> None:
    async with UnitOfWork(create_session_factory(postgres_engine)) as uow:
        original = await uow.users.create(
            username="ExistingName",
            github_user_id=123,
            password_hash="existing-password-hash",
        )
        original_id, created_at = original.id, original.created_at
        await uow.commit()
    refresh = await sign_in(123, "DifferentGitHubLogin")
    async with UnitOfWork(create_session_factory(postgres_engine)) as uow:
        user = await uow.users.get_by_github_user_id(123)
        assert (user.id, user.username, user.created_at, user.password_hash) == (
            original_id,
            "ExistingName",
            created_at,
            "existing-password-hash",
        )
        assert (
            await uow.refresh_tokens.get_by_hash(
                hash_refresh_token(refresh.get_secret_value())
            )
        ).user_id == original_id


async def test_numeric_password_username_is_separate_from_github_identity(
    sign_in: SignIn, postgres_engine: AsyncEngine
) -> None:
    async with UnitOfWork(create_session_factory(postgres_engine)) as uow:
        local = await uow.users.create(
            username="12345", password_hash="existing-password-hash"
        )
        local_id = local.id
        await uow.commit()
    refresh = await sign_in(12345, "12345")
    async with UnitOfWork(create_session_factory(postgres_engine)) as uow:
        local = await uow.users.get_by_id(local_id)
        github = await uow.users.get_by_github_user_id(12345)
        assert local.username == "12345" and local.github_user_id is None
        assert github.id != local.id and github.username == "github:12345"
        assert (
            await uow.refresh_tokens.get_by_hash(
                hash_refresh_token(refresh.get_secret_value())
            )
        ).user_id == github.id


async def test_concurrent_first_logins_create_one_user_and_two_sessions(
    sign_in: SignIn, postgres_engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    barrier = asyncio.Barrier(2)
    original = UserRepository.get_or_create_by_github_user_id

    async def simultaneous(
        self: UserRepository, *, github_user_id: int, username: str
    ) -> User:
        await asyncio.wait_for(barrier.wait(), timeout=10)
        return await original(self, github_user_id=github_user_id, username=username)

    monkeypatch.setattr(UserRepository, "get_or_create_by_github_user_id", simultaneous)
    first, second = await asyncio.wait_for(
        asyncio.gather(sign_in(123, "Alice"), sign_in(123, "Renamed")), timeout=15
    )
    assert first.get_secret_value() != second.get_secret_value()
    async with create_session_factory(postgres_engine)() as session:
        user = (await session.scalars(select(User))).one()
        assert user.github_user_id == 123 and user.username == "github:123"
        tokens = (await session.scalars(select(RefreshToken))).all()
        assert len(tokens) == 2
        assert all(
            token.user_id == user.id and token.revoked_at is None for token in tokens
        )


@pytest.mark.parametrize("existing", [False, True])
@pytest.mark.parametrize("failure", ["refresh", "commit"])
async def test_failure_rolls_back_user_and_session_together(
    sign_in: SignIn,
    postgres_engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
    existing: bool,
    failure: str,
) -> None:
    if existing:
        async with UnitOfWork(create_session_factory(postgres_engine)) as uow:
            await uow.users.create(username="github:123", github_user_id=123)
            await uow.commit()
    original = RefreshTokenRepository.create

    async def fail_after_insert(self: RefreshTokenRepository, **values: object) -> None:
        await original(self, **values)
        raise RuntimeError("example-refresh-failure")

    async def fail_commit(_self: UnitOfWork) -> None:
        raise RuntimeError("example-commit-failure")

    if failure == "refresh":
        monkeypatch.setattr(RefreshTokenRepository, "create", fail_after_insert)
    else:
        monkeypatch.setattr(UnitOfWork, "commit", fail_commit)
    with pytest.raises(RuntimeError):
        await sign_in(123, "Alice")
    async with create_session_factory(postgres_engine)() as session:
        assert await session.scalar(select(func.count()).select_from(User)) == int(
            existing
        )
        assert await session.scalar(select(func.count()).select_from(RefreshToken)) == 0


async def test_hash_collision_preserves_previous_session_and_rolls_back_new_user(
    sign_in: SignIn, postgres_engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    refresh = await sign_in(123, "Alice")
    monkeypatch.setattr(
        "services.auth.generate_refresh_token", refresh.get_secret_value
    )
    with pytest.raises(IntegrityError):
        await sign_in(456, "Bob")
    async with UnitOfWork(create_session_factory(postgres_engine)) as uow:
        assert await uow.users.find_by_github_user_id(456) is None
        token = await uow.refresh_tokens.get_by_hash(
            hash_refresh_token(refresh.get_secret_value())
        )
        assert token.revoked_at is None
        assert token.user_id == (await uow.users.get_by_github_user_id(123)).id
