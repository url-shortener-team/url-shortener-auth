from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

import pytest
from pydantic import ValidationError

from schemas.api_keys import (
    ApiKeyResponse,
    CreateApiKeyRequest,
    CreatedApiKeyResponse,
    VerifyApiKeyRequest,
    VerifyApiKeyResponse,
)


@pytest.mark.parametrize("name", ["a", "a" * 100, "Рабочий ключ", "Build Agent 01"])
def test_api_key_name_is_trimmed_without_changing_content(name: str) -> None:
    request = CreateApiKeyRequest(name=f" \t{name}\n ")
    assert request.name == name


@pytest.mark.parametrize("name", ["", " \t\n", "a" * 101, None, 123])
def test_invalid_api_key_name_is_rejected(name: object) -> None:
    with pytest.raises(ValidationError):
        CreateApiKeyRequest.model_validate({"name": name})


@pytest.mark.parametrize(
    "extra", [{"user_id": str(uuid4())}, {"scopes": ["admin"]}, {"expires_at": None}]
)
def test_creation_does_not_accept_owner_scopes_or_expiry(extra: dict) -> None:
    with pytest.raises(ValidationError):
        CreateApiKeyRequest.model_validate({"name": "Work", **extra})


def test_api_key_metadata_does_not_expose_orm_secrets_or_owner() -> None:
    key = SimpleNamespace(
        id=uuid4(),
        name="Work",
        created_at=datetime(2026, 12, 9, tzinfo=UTC),
        user_id=uuid4(),
        key_hash="private-api-key-hash",
        revoked_at=None,
    )
    response = ApiKeyResponse.model_validate(key)
    assert response.model_dump() == {
        "id": key.id,
        "name": key.name,
        "created_at": key.created_at,
    }
    assert "private-api-key-hash" not in response.model_dump_json()


def test_created_api_key_is_visible_in_json_and_hidden_in_repr() -> None:
    response = CreatedApiKeyResponse(
        id=uuid4(),
        name="Work",
        created_at=datetime(2026, 12, 9, tzinfo=UTC),
        key="example-api-key-for-schema-test",
    )
    assert set(response.model_dump()) == {"id", "name", "created_at", "key"}
    assert response.model_dump()["key"] == response.key
    assert response.key in response.model_dump_json()
    assert response.key not in repr(response)


@pytest.mark.parametrize("model", [ApiKeyResponse, CreatedApiKeyResponse])
def test_api_key_responses_require_aware_creation_date(
    model: type[ApiKeyResponse],
) -> None:
    with pytest.raises(ValidationError):
        model.model_validate(
            {
                "id": uuid4(),
                "name": "Work",
                "created_at": datetime(2026, 12, 9),
                "key": "example-api-key",
            }
        )


def test_created_api_key_cannot_be_empty() -> None:
    with pytest.raises(ValidationError):
        CreatedApiKeyResponse(
            id=uuid4(), name="Work", created_at=datetime.now(UTC), key=""
        )


def test_verification_input_hides_key_and_preserves_exact_value() -> None:
    raw = "  example-api-key-for-verification  "
    request = VerifyApiKeyRequest(api_key=raw)
    assert request.api_key.get_secret_value() == raw
    assert raw not in repr(request)
    assert raw not in request.model_dump_json()


@pytest.mark.parametrize("value", ["", None, 123])
def test_invalid_verification_input_is_rejected(value: object) -> None:
    with pytest.raises(ValidationError):
        VerifyApiKeyRequest.model_validate({"api_key": value})


def test_verification_cannot_supply_user_id_and_hides_input_in_errors() -> None:
    raw = "private-api-key-value"
    with pytest.raises(ValidationError) as caught:
        VerifyApiKeyRequest.model_validate({"api_key": raw, "user_id": str(uuid4())})
    assert raw not in str(caught.value)
    assert "input_value" not in str(caught.value)


def test_verification_returns_only_owner_uuid() -> None:
    user_id = uuid4()
    response = VerifyApiKeyResponse(user_id=user_id)
    assert response.model_dump(mode="json") == {"user_id": str(user_id)}
    with pytest.raises(ValidationError):
        VerifyApiKeyResponse.model_validate({"user_id": "not-a-uuid"})
