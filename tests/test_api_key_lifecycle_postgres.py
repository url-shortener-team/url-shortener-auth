import logging
from collections.abc import AsyncIterator
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from httpx2 import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine
from starlette.types import Receive, Scope, Send

from core.config import DatabaseSettings, InternalServiceSettings, JWTSettings
from core.dependencies import get_database_settings
from db.models.api_key import ApiKey
from db.models.user import User
from db.session import create_session_factory
from utils.api_keys import generate_api_key, hash_api_key

pytestmark = [pytest.mark.anyio, pytest.mark.postgres]
CSRF_HEADERS = {"Origin": "https://app.example.test", "X-CSRF-Protection": "1"}
PASSWORD = "example-password-for-api-key-lifecycle"
MANAGEMENT_PATH = "/api/v1/api-keys"


@pytest.fixture
async def actors(
    internal_app: FastAPI,
    internal_service_settings: InternalServiceSettings,
    postgres_engine: AsyncEngine,
    postgres_settings: DatabaseSettings,
) -> AsyncIterator[SimpleNamespace]:
    internal_app.dependency_overrides[get_database_settings] = lambda: (
        postgres_settings.model_copy(update={"db": postgres_engine.url.database})
    )
    escaped_errors = []

    async def server(scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await internal_app(scope, receive, send)
        except Exception as error:
            escaped_errors.append(type(error).__name__)
            logging.getLogger("api_key_test_server").exception(
                "Exception in ASGI application"
            )

    transport = ASGITransport(app=server)
    async with (
        AsyncClient(transport=transport, base_url="https://auth.example.test") as alice,
        AsyncClient(transport=transport, base_url="https://auth.example.test") as bob,
        AsyncClient(
            transport=transport, base_url="https://auth.example.test"
        ) as backend,
    ):
        yield SimpleNamespace(
            alice=alice,
            bob=bob,
            backend=backend,
            escaped_errors=escaped_errors,
            internal_headers={
                "Authorization": f"Bearer {internal_service_settings.service_token.get_secret_value()}"
            },
        )


async def register_user(client: AsyncClient, username: str) -> SimpleNamespace:
    registered = await client.post(
        "/api/v1/auth/register",
        headers=CSRF_HEADERS,
        json={"username": username, "password": PASSWORD},
    )
    assert registered.status_code == 201
    token = registered.json()["access_token"]
    client.headers["Authorization"] = f"Bearer {token}"
    profile = await client.get("/api/v1/auth/me")
    assert profile.status_code == 200
    return SimpleNamespace(
        id=profile.json()["id"],
        access=token,
        refresh=registered.cookies.get("refresh_token"),
    )


async def issue_key(client: AsyncClient, name: str) -> dict:
    response = await client.post(MANAGEMENT_PATH, json={"name": name})
    assert response.status_code == 201
    assert response.headers["cache-control"] == "no-store"
    assert set(response.json()) == {"id", "name", "created_at", "key"}
    return response.json()


async def test_full_key_lifecycle_keeps_users_and_credential_roles_separate(
    actors: SimpleNamespace,
    postgres_engine: AsyncEngine,
    internal_service_settings: InternalServiceSettings,
    registration_jwt_settings: JWTSettings,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO, logger="sqlalchemy.engine")
    alice = await register_user(actors.alice, "Alice")
    bob = await register_user(actors.bob, "Bob")
    first = await issue_key(actors.alice, "CI")
    spare = await issue_key(actors.alice, "Spare")
    other = await issue_key(actors.bob, "Other")
    non_creation_responses = []

    for client, keys in [(actors.alice, [first, spare]), (actors.bob, [other])]:
        listing = await client.get(MANAGEMENT_PATH, params={"user_id": alice.id})
        assert listing.status_code == 200
        assert {key["id"] for key in listing.json()} == {key["id"] for key in keys}
        assert all(set(key) == {"id", "name", "created_at"} for key in listing.json())
        non_creation_responses.append(listing)

    for key, owner in [(first, alice), (spare, alice), (other, bob)]:
        verified = await actors.backend.post(
            "/internal/api-keys/verify",
            headers=actors.internal_headers,
            json={"api_key": key["key"]},
        )
        assert verified.status_code == 200 and verified.json() == {"user_id": owner.id}
        non_creation_responses.append(verified)

    foreign = await actors.bob.delete(
        f"/api/v1/api-keys/{first['id']}", params={"user_id": alice.id}
    )
    missing = await actors.bob.delete(f"/api/v1/api-keys/{uuid4()}")
    assert foreign.status_code == missing.status_code == 404
    assert foreign.json() == missing.json()
    forged_owner = await actors.bob.post(
        MANAGEMENT_PATH, json={"name": "Forged", "user_id": alice.id}
    )
    assert forged_owner.status_code == 422
    no_service_auth = await actors.backend.post(
        "/internal/api-keys/verify", json={"api_key": first["key"]}
    )
    user_jwt_as_service = await actors.alice.post(
        "/internal/api-keys/verify", json={"api_key": first["key"]}
    )
    api_key_as_jwt = await actors.alice.get(
        MANAGEMENT_PATH, headers={"Authorization": f"Bearer {first['key']}"}
    )
    service_as_jwt = await actors.backend.get(
        MANAGEMENT_PATH, headers=actors.internal_headers
    )
    assert all(
        response.status_code == 401
        for response in (
            no_service_auth,
            user_jwt_as_service,
            api_key_as_jwt,
            service_as_jwt,
        )
    )
    unknown = await actors.backend.post(
        "/internal/api-keys/verify",
        headers=actors.internal_headers,
        json={"api_key": generate_api_key()},
    )
    assert unknown.status_code == 401

    revoked = await actors.alice.delete(f"/api/v1/api-keys/{first['id']}")
    assert revoked.status_code == 204 and revoked.content == b""
    async with create_session_factory(postgres_engine)() as session:
        stored = await session.get(ApiKey, UUID(first["id"]))
        first_revocation = stored.revoked_at
        assert first_revocation is not None
    repeated = await actors.alice.delete(f"/api/v1/api-keys/{first['id']}")
    assert repeated.status_code == 204 and repeated.content == b""
    rejected = await actors.backend.post(
        "/internal/api-keys/verify",
        headers=actors.internal_headers,
        json={"api_key": first["key"]},
    )
    assert rejected.status_code == 401 and rejected.json() == unknown.json()
    remaining = await actors.alice.get(MANAGEMENT_PATH)
    assert remaining.status_code == 200
    assert {key["id"] for key in remaining.json()} == {spare["id"]}
    for key, owner in [(spare, alice), (other, bob)]:
        verified = await actors.backend.post(
            "/internal/api-keys/verify",
            headers=actors.internal_headers,
            json={"api_key": key["key"]},
        )
        assert verified.status_code == 200 and verified.json() == {"user_id": owner.id}
        non_creation_responses.append(verified)

    non_creation_responses.extend(
        [
            foreign,
            missing,
            forged_owner,
            no_service_auth,
            user_jwt_as_service,
            api_key_as_jwt,
            service_as_jwt,
            unknown,
            revoked,
            repeated,
            rejected,
            remaining,
        ]
    )
    sensitive_values = [
        PASSWORD,
        alice.access,
        alice.refresh,
        bob.access,
        bob.refresh,
        internal_service_settings.service_token.get_secret_value(),
        registration_jwt_settings.private_key.get_secret_value(),
    ]
    async with create_session_factory(postgres_engine)() as session:
        stored_keys = (await session.scalars(select(ApiKey))).all()
        assert len(stored_keys) == 3
        by_id = {key.id: key for key in stored_keys}
        for key, owner in [(first, alice), (spare, alice), (other, bob)]:
            record = by_id[UUID(key["id"])]
            assert record.user_id == UUID(owner.id)
            assert record.key_hash == hash_api_key(key["key"])
            assert not hasattr(record, "key")
            assert key["key"] not in [
                getattr(record, column.name) for column in ApiKey.__table__.columns
            ]
            sensitive_values.extend([key["key"], record.key_hash])
        assert by_id[UUID(first["id"])].revoked_at == first_revocation
        assert by_id[UUID(spare["id"])].revoked_at is None
        assert by_id[UUID(other["id"])].revoked_at is None
        users = (await session.scalars(select(User))).all()
        assert len(users) == 2
        sensitive_values.extend(user.password_hash for user in users)
    logs = "\n".join(logging.Formatter().format(record) for record in caplog.records)
    assert not actors.escaped_errors
    for value in sensitive_values:
        assert value not in logs
        for response in non_creation_responses:
            assert value not in response.text
            assert value not in str(response.request.url)


async def test_real_key_hash_collision_has_safe_server_logs_and_preserves_previous_key(
    actors: SimpleNamespace,
    postgres_engine: AsyncEngine,
    internal_service_settings: InternalServiceSettings,
    registration_jwt_settings: JWTSettings,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO, logger="sqlalchemy.engine")
    alice = await register_user(actors.alice, "Alice")
    first = await issue_key(actors.alice, "First")
    monkeypatch.setattr("services.api_keys.generate_api_key", lambda: first["key"])
    failed = await actors.alice.post(MANAGEMENT_PATH, json={"name": "Collision"})
    assert failed.status_code == 500 and failed.json()["code"] == "internal_error"
    assert "set-cookie" not in failed.headers
    verified = await actors.backend.post(
        "/internal/api-keys/verify",
        headers=actors.internal_headers,
        json={"api_key": first["key"]},
    )
    assert verified.status_code == 200 and verified.json() == {"user_id": alice.id}
    listing = await actors.alice.get(MANAGEMENT_PATH)
    assert listing.status_code == 200
    assert listing.json() == [
        {name: first[name] for name in ("id", "name", "created_at")}
    ]
    async with create_session_factory(postgres_engine)() as session:
        keys = (await session.scalars(select(ApiKey))).all()
        assert len(keys) == 1 and keys[0].revoked_at is None
        assert keys[0].key_hash == hash_api_key(first["key"])
        user = await session.get(User, UUID(alice.id))
        password_hash = user.password_hash
    logs = "\n".join(logging.Formatter().format(record) for record in caplog.records)
    assert not actors.escaped_errors
    assert "Unhandled application error (IntegrityError)." in logs
    for secret in (
        PASSWORD,
        password_hash,
        first["key"],
        hash_api_key(first["key"]),
        alice.access,
        alice.refresh,
        internal_service_settings.service_token.get_secret_value(),
        registration_jwt_settings.private_key.get_secret_value(),
    ):
        assert secret not in logs
        for response in (failed, verified, listing):
            assert secret not in response.text
            assert secret not in str(response.request.url)
