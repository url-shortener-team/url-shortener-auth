import asyncio
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DataError, IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine

from db.models.api_key import ApiKey
from db.models.refresh_token import RefreshToken
from db.models.user import User
from db.session import create_session_factory

pytestmark = [pytest.mark.anyio, pytest.mark.postgres]


@pytest.fixture
async def owner(postgres_engine: AsyncEngine) -> User:
    async with create_session_factory(postgres_engine)() as session:
        user = User(username=f"owner_{uuid4().hex}", password_hash="test-password-hash")
        session.add(user)
        await session.commit()
        return user


async def test_tables_are_created_only_in_auth(postgres_engine: AsyncEngine) -> None:
    async with postgres_engine.connect() as connection:
        result = await connection.execute(
            text(
                "SELECT schemaname, tablename FROM pg_tables "
                "WHERE tablename IN ('users', 'api_keys', 'refresh_tokens')"
            )
        )
        assert set(result.all()) == {
            ("auth", "users"),
            ("auth", "api_keys"),
            ("auth", "refresh_tokens"),
        }


async def test_password_user_has_generated_uuid_and_utc_created_at(owner: User) -> None:
    assert isinstance(owner.id, UUID)
    assert owner.created_at.utcoffset() == timedelta(0)
    assert owner.github_user_id is None


async def test_github_user_does_not_require_password(
    postgres_engine: AsyncEngine,
) -> None:
    async with create_session_factory(postgres_engine)() as session:
        user = User(username=f"github_{uuid4().hex}", github_user_id=1001)
        session.add(user)
        await session.commit()
        assert user.password_hash is None
        assert user.github_user_id == 1001


async def test_both_credentials_are_allowed(postgres_engine: AsyncEngine) -> None:
    async with create_session_factory(postgres_engine)() as session:
        user = User(
            username=f"both_{uuid4().hex}",
            password_hash="test-password-hash",
            github_user_id=1002,
        )
        session.add(user)
        await session.commit()
        assert user.id is not None


async def test_user_without_credentials_is_rejected(
    postgres_engine: AsyncEngine,
) -> None:
    async with create_session_factory(postgres_engine)() as session:
        session.add(User(username=f"invalid_{uuid4().hex}"))
        with pytest.raises(IntegrityError) as caught:
            await session.commit()
        assert "ck_users_credentials_required" in str(caught.value.orig)


async def test_username_is_unique_without_case(postgres_engine: AsyncEngine) -> None:
    factory = create_session_factory(postgres_engine)
    username = f"Alice_{uuid4().hex}"
    async with factory() as session:
        session.add(User(username=username, password_hash="test-password-hash"))
        await session.commit()
    async with factory() as session:
        session.add(User(username=username.swapcase(), password_hash="another-hash"))
        with pytest.raises(IntegrityError) as caught:
            await session.commit()
        assert "uq_users_username_ci" in str(caught.value.orig)


async def test_concurrent_username_creation_has_one_winner(
    postgres_engine: AsyncEngine,
) -> None:
    factory = create_session_factory(postgres_engine)
    username = f"Concurrent_{uuid4().hex}"

    async def insert_user(name: str) -> bool:
        async with factory() as session:
            session.add(User(username=name, password_hash="test-password-hash"))
            try:
                await session.commit()
            except IntegrityError as error:
                assert "uq_users_username_ci" in str(error.orig)
                await session.rollback()
                return False
            return True

    results = await asyncio.gather(
        insert_user(username), insert_user(username.swapcase())
    )
    assert sorted(results) == [False, True]


async def test_github_id_is_unique(postgres_engine: AsyncEngine) -> None:
    factory = create_session_factory(postgres_engine)
    async with factory() as session:
        session.add(User(username=f"github_a_{uuid4().hex}", github_user_id=1003))
        await session.commit()
    async with factory() as session:
        session.add(User(username=f"github_b_{uuid4().hex}", github_user_id=1003))
        with pytest.raises(IntegrityError) as caught:
            await session.commit()
        assert "uq_users_github_user_id" in str(caught.value.orig)


async def test_username_length_is_enforced_by_postgres(
    postgres_engine: AsyncEngine,
) -> None:
    async with create_session_factory(postgres_engine)() as session:
        session.add(User(username="a" * 65, password_hash="test-password-hash"))
        with pytest.raises(DataError):
            await session.commit()


async def test_api_key_stores_owner_hash_and_revocation(
    postgres_engine: AsyncEngine, owner: User
) -> None:
    revoked_at = datetime.now(UTC)
    factory = create_session_factory(postgres_engine)
    async with factory() as session:
        key = ApiKey(
            user_id=owner.id,
            name="Integration key",
            key_hash=uuid4().hex,
            revoked_at=revoked_at,
        )
        session.add(key)
        await session.commit()
        key_id = key.id
    async with factory() as session:
        stored = await session.get(ApiKey, key_id)
        assert stored is not None
        assert stored.user_id == owner.id
        assert stored.name == "Integration key"
        assert stored.key_hash == key.key_hash
        assert stored.revoked_at == revoked_at
        assert stored.created_at.utcoffset() == timedelta(0)


async def test_refresh_token_stores_expiry_and_revocation(
    postgres_engine: AsyncEngine, owner: User
) -> None:
    revoked_at = datetime.now(UTC)
    expires_at = revoked_at + timedelta(days=7)
    factory = create_session_factory(postgres_engine)
    async with factory() as session:
        token = RefreshToken(
            user_id=owner.id,
            token_hash=uuid4().hex,
            expires_at=expires_at,
            revoked_at=revoked_at,
        )
        session.add(token)
        await session.commit()
        token_id = token.id
    async with factory() as session:
        stored = await session.get(RefreshToken, token_id)
        assert stored is not None
        assert stored.user_id == owner.id
        assert stored.token_hash == token.token_hash
        assert stored.expires_at == expires_at
        assert stored.revoked_at == revoked_at
        assert stored.created_at.utcoffset() == timedelta(0)


@pytest.mark.parametrize("model", [ApiKey, RefreshToken])
async def test_token_owner_must_exist(
    postgres_engine: AsyncEngine, model: type[ApiKey] | type[RefreshToken]
) -> None:
    record = (
        ApiKey(user_id=uuid4(), name="Orphan", key_hash=uuid4().hex)
        if model is ApiKey
        else RefreshToken(
            user_id=uuid4(),
            token_hash=uuid4().hex,
            expires_at=datetime.now(UTC) + timedelta(days=7),
        )
    )
    async with create_session_factory(postgres_engine)() as session:
        session.add(record)
        with pytest.raises(IntegrityError) as caught:
            await session.commit()
        assert f"fk_{model.__tablename__}_user_id_users" in str(caught.value.orig)


@pytest.mark.parametrize("model", [ApiKey, RefreshToken])
async def test_token_hash_must_be_unique(
    postgres_engine: AsyncEngine, owner: User, model: type[ApiKey] | type[RefreshToken]
) -> None:
    token_hash = uuid4().hex
    factory = create_session_factory(postgres_engine)
    for attempt in range(2):
        record = (
            ApiKey(user_id=owner.id, name="Key", key_hash=token_hash)
            if model is ApiKey
            else RefreshToken(
                user_id=owner.id,
                token_hash=token_hash,
                expires_at=datetime.now(UTC) + timedelta(days=7),
            )
        )
        async with factory() as session:
            session.add(record)
            if attempt == 0:
                await session.commit()
            else:
                with pytest.raises(IntegrityError) as caught:
                    await session.commit()
                field = "key_hash" if model is ApiKey else "token_hash"
                assert f"uq_{model.__tablename__}_{field}" in str(caught.value.orig)
