from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

import pytest
from pydantic import ValidationError

from schemas.auth import AuthResponse, CredentialsRequest, UserResponse


@pytest.mark.parametrize("username", ["AbC", "Alice_123-name", "a" * 64])
@pytest.mark.parametrize("password", ["p" * 15, "p" * 128, " пароль с пробелами "])
def test_credentials_preserve_case_and_password(username: str, password: str) -> None:
    credentials = CredentialsRequest(username=username, password=password)
    assert credentials.username == username
    assert credentials.password.get_secret_value() == password
    assert password not in repr(credentials)
    assert password not in credentials.model_dump_json()


@pytest.mark.parametrize(
    "username",
    [
        "ab",
        "a" * 65,
        " Alice",
        "Alice ",
        "Alice\n",
        "Алиса",
        "ali.ce",
        "ali/ce",
        "alice\x00",
    ],
)
def test_invalid_username_is_rejected(username: str) -> None:
    with pytest.raises(ValidationError):
        CredentialsRequest(username=username, password="a" * 15)


@pytest.mark.parametrize("password", ["a" * 14, "a" * 129])
def test_password_length_is_validated_without_exposing_input(password: str) -> None:
    with pytest.raises(ValidationError) as caught:
        CredentialsRequest(username="Alice", password=password)
    assert password not in str(caught.value)


def test_credentials_do_not_accept_extra_fields() -> None:
    with pytest.raises(ValidationError):
        CredentialsRequest.model_validate(
            {"username": "Alice", "password": "a" * 15, "email": "alice@example.test"}
        )


def test_auth_response_contains_only_access_token_fields() -> None:
    response = AuthResponse(access_token="access-token")
    assert response.model_dump() == {
        "access_token": "access-token",
        "token_type": "bearer",
        "expires_in": 900,
    }
    assert "access-token" not in repr(response)


@pytest.mark.parametrize(
    "fields", [{"access_token": ""}, {"token_type": "basic"}, {"expires_in": 0}]
)
def test_invalid_auth_response_is_rejected(fields: dict) -> None:
    with pytest.raises(ValidationError):
        AuthResponse.model_validate({"access_token": "access-token", **fields})


def test_user_response_does_not_expose_orm_credentials() -> None:
    user = SimpleNamespace(
        id=uuid4(),
        username="Alice",
        created_at=datetime(2026, 12, 7, tzinfo=UTC),
        password_hash="password-hash",
        github_user_id=123,
    )
    response = UserResponse.model_validate(user)
    assert response.model_dump() == {
        "id": user.id,
        "username": "Alice",
        "created_at": user.created_at,
    }


def test_user_response_requires_timezone() -> None:
    with pytest.raises(ValidationError):
        UserResponse(id=uuid4(), username="Alice", created_at=datetime(2026, 12, 7))
