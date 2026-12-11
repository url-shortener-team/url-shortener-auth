from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field


class GitHubProfile(BaseModel):
    model_config = ConfigDict(extra="ignore", hide_input_in_errors=True)

    id: int = Field(gt=0, le=2**63 - 1, strict=True)
    login: str = Field(min_length=1, max_length=64)


class GitHubOAuthError(StrEnum):
    ACCESS_DENIED = "access_denied"
    INVALID_STATE = "invalid_state"
    AUTHENTICATION_FAILED = "authentication_failed"
    PROVIDER_UNAVAILABLE = "provider_unavailable"
