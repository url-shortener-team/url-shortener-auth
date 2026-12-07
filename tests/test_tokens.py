import base64
import hashlib
import json
import threading
from datetime import UTC, datetime
from uuid import uuid4

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from cryptography.hazmat.primitives.serialization import (
    BestAvailableEncryption,
    Encoding,
    NoEncryption,
    PrivateFormat,
    PublicFormat,
)
from pydantic import ValidationError

from core.config import JWTSettings
from core.exceptions import AuthenticationError
from schemas.auth import AccessTokenClaims
from utils.tokens import JWTManager, generate_refresh_token, hash_refresh_token


def pem_settings(
    private: rsa.RSAPrivateKey | ec.EllipticCurvePrivateKey, **overrides: object
) -> JWTSettings:
    values = {
        "private_key": private.private_bytes(
            Encoding.PEM, PrivateFormat.PKCS8, NoEncryption()
        ).decode(),
        "public_key": private.public_key()
        .public_bytes(Encoding.PEM, PublicFormat.SubjectPublicKeyInfo)
        .decode(),
        "algorithm": "RS256",
        "issuer": "url-shortener-auth",
        "audience": "url-shortener-api",
        "access_token_ttl_seconds": 900,
        **overrides,
    }
    return JWTSettings(_env_file=None, **values)


@pytest.fixture(scope="session")
def private_key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


@pytest.fixture(scope="session")
def jwt_manager(private_key: rsa.RSAPrivateKey) -> JWTManager:
    return JWTManager(pem_settings(private_key))


@pytest.fixture
def payload() -> dict:
    now = int(datetime.now(UTC).timestamp())
    return {
        "sub": str(uuid4()),
        "iss": "url-shortener-auth",
        "aud": "url-shortener-api",
        "iat": now,
        "exp": now + 900,
    }


@pytest.mark.anyio
async def test_access_token_round_trip_and_public_key_verification(
    jwt_manager: JWTManager, private_key: rsa.RSAPrivateKey
) -> None:
    user_id = uuid4()
    token = await jwt_manager.create_access_token(user_id)
    claims = await jwt_manager.decode_access_token(token)
    assert claims.sub == user_id
    assert claims.exp - claims.iat == 900
    assert jwt.get_unverified_header(token)["alg"] == "RS256"
    decoded = jwt.decode(
        token,
        private_key.public_key(),
        algorithms=["RS256"],
        issuer="url-shortener-auth",
        audience="url-shortener-api",
    )
    assert decoded == claims.model_dump(mode="json")
    assert set(decoded) == {"sub", "iss", "aud", "iat", "exp"}


@pytest.mark.anyio
async def test_access_token_uses_configured_issuer_audience_and_lifetime(
    private_key: rsa.RSAPrivateKey,
) -> None:
    manager = JWTManager(
        pem_settings(
            private_key,
            issuer="test-issuer",
            audience="test-audience",
            access_token_ttl_seconds=60,
        )
    )
    claims = await manager.decode_access_token(
        await manager.create_access_token(uuid4())
    )
    assert claims.iss == "test-issuer"
    assert claims.aud == "test-audience"
    assert claims.exp - claims.iat == 60


@pytest.mark.anyio
@pytest.mark.parametrize("missing", ["sub", "iss", "aud", "iat", "exp"])
async def test_missing_claim_is_rejected(
    jwt_manager: JWTManager, private_key: rsa.RSAPrivateKey, payload: dict, missing: str
) -> None:
    del payload[missing]
    token = jwt.encode(payload, private_key, algorithm="RS256")
    with pytest.raises(AuthenticationError):
        await jwt_manager.decode_access_token(token)


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("iss", "wrong-issuer"),
        ("aud", "wrong-audience"),
        ("aud", ["url-shortener-api"]),
        ("sub", "not-a-uuid"),
        ("sub", 123),
        ("iat", "0"),
        ("iat", False),
        ("iat", {}),
        ("exp", []),
    ],
)
async def test_invalid_claim_is_rejected(
    jwt_manager: JWTManager,
    private_key: rsa.RSAPrivateKey,
    payload: dict,
    field: str,
    value: object,
) -> None:
    payload[field] = value
    token = jwt.encode(payload, private_key, algorithm="RS256")
    with pytest.raises(AuthenticationError):
        await jwt_manager.decode_access_token(token)


@pytest.mark.anyio
@pytest.mark.parametrize(
    "condition", ["expired", "future-iat", "future-nbf", "string-exp", "float-exp"]
)
async def test_invalid_times_are_rejected(
    jwt_manager: JWTManager,
    private_key: rsa.RSAPrivateKey,
    payload: dict,
    condition: str,
) -> None:
    now = int(datetime.now(UTC).timestamp())
    if condition == "expired":
        payload.update(iat=now - 1000, exp=now - 100)
    elif condition == "future-iat":
        payload["iat"] = now + 60
    elif condition == "future-nbf":
        payload["nbf"] = now + 60
    elif condition == "string-exp":
        payload["exp"] = str(payload["exp"])
    else:
        payload["exp"] = float(payload["exp"])
    with pytest.raises(AuthenticationError):
        await jwt_manager.decode_access_token(
            jwt.encode(payload, private_key, algorithm="RS256")
        )


@pytest.mark.anyio
@pytest.mark.parametrize("algorithm", ["HS256", "RS512", "none"])
async def test_other_algorithms_cannot_be_selected_by_header(
    jwt_manager: JWTManager,
    private_key: rsa.RSAPrivateKey,
    payload: dict,
    algorithm: str,
) -> None:
    key = {"HS256": "example-hmac-key-" * 4, "RS512": private_key, "none": None}[
        algorithm
    ]
    token = jwt.encode(payload, key, algorithm=algorithm)
    with pytest.raises(AuthenticationError):
        await jwt_manager.decode_access_token(token)


@pytest.mark.anyio
async def test_tampered_payload_is_rejected(jwt_manager: JWTManager) -> None:
    token = await jwt_manager.create_access_token(uuid4())
    parts = token.split(".")
    payload = json.loads(base64.urlsafe_b64decode(parts[1] + "=="))
    payload["sub"] = str(uuid4())
    parts[1] = (
        base64.urlsafe_b64encode(json.dumps(payload).encode()).decode().rstrip("=")
    )
    with pytest.raises(AuthenticationError):
        await jwt_manager.decode_access_token(".".join(parts))


@pytest.mark.anyio
async def test_token_signed_by_another_key_is_rejected(
    jwt_manager: JWTManager, payload: dict
) -> None:
    other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    with pytest.raises(AuthenticationError):
        await jwt_manager.decode_access_token(
            jwt.encode(payload, other, algorithm="RS256")
        )


@pytest.mark.anyio
@pytest.mark.parametrize("token", ["", "invalid-token", "a.b.c"])
async def test_malformed_tokens_use_existing_authentication_error(
    jwt_manager: JWTManager, token: str
) -> None:
    with pytest.raises(AuthenticationError) as caught:
        await jwt_manager.decode_access_token(token)
    assert caught.value.args == ()


@pytest.mark.parametrize(
    "condition",
    [
        "invalid-private",
        "invalid-public",
        "non-rsa",
        "weak-rsa",
        "mismatched",
        "encrypted",
    ],
)
def test_invalid_key_configuration_is_rejected_without_exposing_keys(
    private_key: rsa.RSAPrivateKey, condition: str
) -> None:
    settings = pem_settings(private_key)
    if condition == "invalid-private":
        settings = pem_settings(private_key, private_key="invalid-private-pem")
    elif condition == "invalid-public":
        settings = pem_settings(private_key, public_key="invalid-public-pem")
    elif condition == "non-rsa":
        settings = pem_settings(ec.generate_private_key(ec.SECP256R1()))
    elif condition == "weak-rsa":
        settings = pem_settings(
            rsa.generate_private_key(public_exponent=65537, key_size=1024)
        )
    elif condition == "mismatched":
        other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        settings = pem_settings(private_key, public_key=pem_settings(other).public_key)
    else:
        encrypted = private_key.private_bytes(
            Encoding.PEM,
            PrivateFormat.PKCS8,
            BestAvailableEncryption(b"test-encryption-password"),
        )
        settings = pem_settings(private_key, private_key=encrypted.decode())
    with pytest.raises(ValueError) as caught:
        JWTManager(settings)
    assert settings.private_key.get_secret_value() not in str(caught.value)


@pytest.mark.anyio
async def test_jwt_operations_execute_outside_event_loop_thread(
    private_key: rsa.RSAPrivateKey, monkeypatch: pytest.MonkeyPatch
) -> None:
    manager = JWTManager(pem_settings(private_key))
    event_loop_thread = threading.get_ident()
    claims = AccessTokenClaims(sub=uuid4(), iss="issuer", aud="audience", iat=1, exp=2)

    def encode(user_id: object) -> str:
        assert threading.get_ident() != event_loop_thread
        return "token"

    def decode(token: str) -> AccessTokenClaims:
        assert threading.get_ident() != event_loop_thread
        return claims

    monkeypatch.setattr(manager, "_create_access_token", encode)
    monkeypatch.setattr(manager, "_decode_access_token", decode)
    assert await manager.create_access_token(uuid4()) == "token"
    assert await manager.decode_access_token("token") == claims


def test_claims_require_positive_lifetime() -> None:
    with pytest.raises(ValidationError):
        AccessTokenClaims(sub=uuid4(), iss="issuer", aud="audience", iat=2, exp=1)


def test_refresh_tokens_are_unique_with_32_random_bytes_and_stable_hash() -> None:
    tokens = {generate_refresh_token() for _ in range(100)}
    assert len(tokens) == 100
    for token in tokens:
        assert len(base64.urlsafe_b64decode(token + "=")) == 32
        hashed = hash_refresh_token(token)
        assert hashed == hashlib.sha256(token.encode()).hexdigest()
        assert len(hashed) == 64
        assert token not in hashed
