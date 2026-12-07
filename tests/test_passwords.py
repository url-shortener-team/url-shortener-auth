import threading
from types import SimpleNamespace

import pytest
from argon2 import extract_parameters
from argon2.profiles import RFC_9106_LOW_MEMORY

from utils import passwords


@pytest.mark.anyio
async def test_password_hash_round_trip_preserves_unicode_and_spaces() -> None:
    password = " длинный пароль с пробелами "
    password_hash = await passwords.hash_password(password)
    assert password not in password_hash
    assert extract_parameters(password_hash) == RFC_9106_LOW_MEMORY
    assert await passwords.verify_password(password, password_hash)
    assert not await passwords.verify_password(password.strip(), password_hash)


@pytest.mark.anyio
async def test_hashes_of_same_password_have_different_salts() -> None:
    password = "example-password-for-tests"
    first = await passwords.hash_password(password)
    second = await passwords.hash_password(password)
    assert first != second
    assert await passwords.verify_password(password, first)
    assert await passwords.verify_password(password, second)


@pytest.mark.anyio
@pytest.mark.parametrize("password_hash", ["", "invalid-hash", "$argon2id$broken"])
async def test_invalid_stored_hash_cannot_authenticate(password_hash: str) -> None:
    assert not await passwords.verify_password(
        "example-password-for-tests", password_hash
    )


@pytest.mark.anyio
async def test_password_operations_execute_outside_event_loop_thread(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    event_loop_thread = threading.get_ident()
    calls = []

    def hash_password(password: str) -> str:
        assert threading.get_ident() != event_loop_thread
        calls.append("hash")
        return "test-hash"

    def verify_password(password_hash: str, password: str) -> bool:
        assert threading.get_ident() != event_loop_thread
        assert password_hash == "test-hash"
        calls.append("verify")
        return True

    monkeypatch.setattr(
        passwords,
        "_password_hasher",
        SimpleNamespace(hash=hash_password, verify=verify_password),
    )
    assert await passwords.hash_password("password") == "test-hash"
    assert await passwords.verify_password("password", "test-hash")
    assert calls == ["hash", "verify"]
