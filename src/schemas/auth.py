from typing import Literal, Self
from uuid import UUID

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    SecretStr,
    model_validator,
)


class CredentialsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    username: str = Field(min_length=3, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")
    password: SecretStr = Field(min_length=15, max_length=128)


class AuthResponse(BaseModel):
    access_token: str = Field(min_length=1, repr=False)
    token_type: Literal["bearer"] = "bearer"
    expires_in: int = Field(default=900, gt=0)


class UserResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    username: str
    created_at: AwareDatetime


class SessionTokens(BaseModel):
    access_token: SecretStr = Field(min_length=1)
    refresh_token: SecretStr = Field(min_length=1)
    expires_in: int = Field(gt=0)


class AccessTokenClaims(BaseModel):
    model_config = ConfigDict(hide_input_in_errors=True)

    sub: UUID
    iss: str
    aud: str
    iat: int = Field(ge=0, strict=True)
    exp: int = Field(gt=0, strict=True)

    @model_validator(mode="after")
    def validate_lifetime(self) -> Self:
        if self.exp <= self.iat:
            raise ValueError("Token expiry must be later than its issue time")
        return self
