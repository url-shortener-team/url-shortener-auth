from typing import Literal, Self

from pydantic import (
    AnyHttpUrl,
    Field,
    SecretStr,
    field_validator,
    model_validator,
)
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        hide_input_in_errors=True,
    )

    app_name: str = Field(default="URL Shortener Auth Service", min_length=1)
    app_debug: bool = False
    app_docs_enabled: bool = True


class DatabaseSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="POSTGRES_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        hide_input_in_errors=True,
    )

    host: str = Field(default="localhost", min_length=1)
    port: int = Field(default=5432, ge=1, le=65535)
    db: str = Field(default="url_shortener", min_length=1)
    user: str = Field(default="app", min_length=1)
    password: SecretStr = Field(min_length=1)


class JWTSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="JWT_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        hide_input_in_errors=True,
    )

    private_key: SecretStr = Field(min_length=1)
    public_key: str = Field(min_length=1)
    algorithm: Literal["RS256"] = "RS256"
    issuer: str = Field(default="url-shortener-auth", min_length=1)
    audience: str = Field(default="url-shortener-api", min_length=1)
    access_token_ttl_seconds: int = Field(default=900, gt=0)


class InternalServiceSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="INTERNAL_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        hide_input_in_errors=True,
    )

    service_token: SecretStr = Field(min_length=1)

    @field_validator("service_token")
    @classmethod
    def validate_service_token(cls, token: SecretStr) -> SecretStr:
        if any(character.isspace() for character in token.get_secret_value()):
            raise ValueError("Internal service token must not contain whitespace")
        return token


class GitHubSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="GITHUB_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        hide_input_in_errors=True,
    )

    client_id: str = Field(min_length=1, pattern=r"^\S+$")
    client_secret: SecretStr = Field(min_length=1)
    redirect_uri: AnyHttpUrl
    frontend_redirect_uri: AnyHttpUrl
    session_secret_key: SecretStr = Field(min_length=32)
    state_ttl_seconds: int = Field(default=600, gt=0)
    http_timeout_seconds: float = Field(default=5.0, gt=0, allow_inf_nan=False)
    cookie_name: str = Field(default="github_oauth", pattern=r"^[A-Za-z0-9_-]+$")
    cookie_path: str = Field(
        default="/api/v1/auth/github", pattern=r"^/[A-Za-z0-9/_-]*$"
    )
    cookie_secure: bool = True

    @field_validator("client_secret", "session_secret_key")
    @classmethod
    def validate_secret(cls, value: SecretStr) -> SecretStr:
        if any(character.isspace() for character in value.get_secret_value()):
            raise ValueError("GitHub OAuth secrets must not contain whitespace")
        return value

    @field_validator("redirect_uri", "frontend_redirect_uri")
    @classmethod
    def validate_redirect_uri(cls, url: AnyHttpUrl) -> AnyHttpUrl:
        if (
            url.username is not None
            or url.password is not None
            or url.query is not None
            or url.fragment is not None
            or "*" in (url.host or "")
        ):
            raise ValueError(
                "Redirect URLs must not contain credentials, query parameters, "
                "fragments or wildcard hosts"
            )
        return url


class AuthSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="AUTH_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        hide_input_in_errors=True,
    )

    refresh_token_ttl_seconds: int = Field(default=604800, gt=0)
    cookie_name: str = Field(default="refresh_token", pattern=r"^[A-Za-z0-9_-]+$")
    cookie_path: str = Field(default="/api/v1/auth", pattern=r"^/[A-Za-z0-9/_-]*$")
    cookie_secure: bool = True
    cookie_samesite: Literal["lax", "strict", "none"] = "lax"
    allowed_origins: list[str] = Field(default_factory=list)

    @field_validator("allowed_origins")
    @classmethod
    def validate_origins(cls, origins: list[str]) -> list[str]:
        result = []
        for origin in origins:
            url = AnyHttpUrl(origin)
            if (
                url.username is not None
                or url.password is not None
                or url.path not in (None, "/")
                or url.query is not None
                or url.fragment is not None
                or "*" in (url.host or "")
            ):
                raise ValueError(
                    "Allowed origins must contain only an HTTP(S) scheme, host and port"
                )
            result.append(str(url).removesuffix("/"))
        return result

    @model_validator(mode="after")
    def validate_cookie_security(self) -> Self:
        if self.cookie_samesite == "none" and not self.cookie_secure:
            raise ValueError("SameSite=None requires a Secure cookie")
        return self
