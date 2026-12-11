import hashlib
import secrets
from base64 import urlsafe_b64encode
from datetime import UTC, datetime, timedelta
from secrets import compare_digest

from schemas.github import OAuthSessionData


def create_oauth_session(ttl_seconds: int) -> OAuthSessionData:
    return OAuthSessionData(
        state=secrets.token_urlsafe(32),
        code_verifier=secrets.token_urlsafe(32),
        expires_at=datetime.now(UTC) + timedelta(seconds=ttl_seconds),
    )


def create_pkce_challenge(code_verifier: str) -> str:
    digest = hashlib.sha256(code_verifier.encode("ascii")).digest()
    return urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def is_oauth_session_valid(data: OAuthSessionData, state: str | None) -> bool:
    expected_state = data.state.get_secret_value()
    return (
        state is not None
        and state.isascii()
        and expected_state.isascii()
        and compare_digest(expected_state, state)
        and data.expires_at > datetime.now(UTC)
    )
