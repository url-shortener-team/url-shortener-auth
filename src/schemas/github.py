import re
from enum import StrEnum

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    SecretStr,
    field_validator,
)


class OAuthSessionData(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    state: SecretStr = Field(min_length=1, max_length=128)
    code_verifier: SecretStr = Field(min_length=43, max_length=128)
    expires_at: AwareDatetime

    @field_validator("code_verifier")
    @classmethod
    def validate_code_verifier(cls, value: SecretStr) -> SecretStr:
        if re.fullmatch(r"[A-Za-z0-9._~-]{43,128}", value.get_secret_value()) is None:
            raise ValueError(
                "PKCE verifier must contain only unreserved ASCII characters"
            )
        return value


class GitHubProfile(BaseModel):
    model_config = ConfigDict(extra="ignore", hide_input_in_errors=True)

    id: int = Field(gt=0, le=2**63 - 1, strict=True)
    login: str = Field(min_length=1, max_length=64)


class GitHubOAuthError(StrEnum):
    ACCESS_DENIED = "access_denied"
    INVALID_STATE = "invalid_state"
    AUTHENTICATION_FAILED = "authentication_failed"
    PROVIDER_UNAVAILABLE = "provider_unavailable"
