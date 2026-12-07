import hashlib
import secrets
from asyncio import to_thread
from datetime import UTC, datetime
from uuid import UUID

import jwt
from cryptography.exceptions import UnsupportedAlgorithm
from cryptography.hazmat.primitives.asymmetric.rsa import RSAPrivateKey, RSAPublicKey
from cryptography.hazmat.primitives.serialization import (
    load_pem_private_key,
    load_pem_public_key,
)
from pydantic import ValidationError

from core.config import JWTSettings
from core.exceptions import AuthenticationError
from schemas.auth import AccessTokenClaims


class JWTManager:
    def __init__(self, settings: JWTSettings) -> None:
        try:
            private_key = load_pem_private_key(
                settings.private_key.get_secret_value().encode(), password=None
            )
            public_key = load_pem_public_key(settings.public_key.encode())
        except ValueError, TypeError, UnsupportedAlgorithm:
            raise ValueError(
                "JWT keys must contain valid, unencrypted PEM data"
            ) from None
        if not isinstance(private_key, RSAPrivateKey) or not isinstance(
            public_key, RSAPublicKey
        ):
            raise ValueError("JWT keys must be RSA keys")
        if private_key.key_size < 2048:
            raise ValueError("JWT RSA keys must be at least 2048 bits")
        if private_key.public_key().public_numbers() != public_key.public_numbers():
            raise ValueError("JWT public key must match the private key")
        self._private_key = private_key
        self._public_key = public_key
        self._issuer = settings.issuer
        self._audience = settings.audience
        self._ttl_seconds = settings.access_token_ttl_seconds

    @property
    def access_token_ttl_seconds(self) -> int:
        return self._ttl_seconds

    async def create_access_token(self, user_id: UUID) -> str:
        return await to_thread(self._create_access_token, user_id)

    async def decode_access_token(self, token: str) -> AccessTokenClaims:
        return await to_thread(self._decode_access_token, token)

    def _create_access_token(self, user_id: UUID) -> str:
        issued_at = int(datetime.now(UTC).timestamp())
        claims = AccessTokenClaims(
            sub=user_id,
            iss=self._issuer,
            aud=self._audience,
            iat=issued_at,
            exp=issued_at + self._ttl_seconds,
        )
        return jwt.encode(
            claims.model_dump(mode="json"), self._private_key, algorithm="RS256"
        )

    def _decode_access_token(self, token: str) -> AccessTokenClaims:
        try:
            payload = jwt.decode(
                token,
                self._public_key,
                algorithms=["RS256"],
                issuer=self._issuer,
                audience=self._audience,
                options={
                    "require": ["sub", "iss", "aud", "iat", "exp"],
                    "strict_aud": True,
                },
            )
            return AccessTokenClaims.model_validate(payload)
        except jwt.InvalidTokenError, ValidationError:
            raise AuthenticationError from None


def generate_refresh_token() -> str:
    return secrets.token_urlsafe(32)


def hash_refresh_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()
