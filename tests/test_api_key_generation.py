import base64
import re
from unittest.mock import Mock

import pytest

from utils.api_keys import generate_api_key, hash_api_key


def test_api_keys_have_32_random_bytes_and_are_independent() -> None:
    keys = {generate_api_key() for _ in range(32)}
    assert len(keys) == 32
    for key in keys:
        assert re.fullmatch(r"usk_[A-Za-z0-9_-]{43}", key)
        assert len(base64.urlsafe_b64decode(key[4:] + "=")) == 32


def test_api_key_generator_uses_secure_token_generation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    generator = Mock(return_value="random-value")
    monkeypatch.setattr("utils.api_keys.secrets.token_urlsafe", generator)
    assert generate_api_key() == "usk_random-value"
    generator.assert_called_once_with(32)


def test_api_key_hash_is_sha256_of_exact_full_key() -> None:
    assert (
        hash_api_key("")
        == "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
    )
    keys = ["usk_example", "example", "usk_Example", " usk_example "]
    assert len({hash_api_key(key) for key in keys}) == len(keys)
    for key in keys:
        assert re.fullmatch(r"[0-9a-f]{64}", hash_api_key(key))
