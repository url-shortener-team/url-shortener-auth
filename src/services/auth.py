from datetime import UTC, datetime, timedelta
from uuid import UUID

from pydantic import SecretStr

from core.config import AuthSettings
from core.exceptions import AuthenticationError
from db.uow import UnitOfWork
from schemas.auth import CredentialsRequest, SessionTokens, UserResponse
from schemas.github import GitHubProfile
from utils.passwords import hash_password, verify_password
from utils.tokens import JWTManager, generate_refresh_token, hash_refresh_token


class AuthService:
    def __init__(
        self, uow: UnitOfWork, jwt_manager: JWTManager, settings: AuthSettings
    ) -> None:
        self._uow = uow
        self._jwt_manager = jwt_manager
        self._settings = settings

    async def register(self, credentials: CredentialsRequest) -> SessionTokens:
        password_hash = await hash_password(credentials.password.get_secret_value())
        user = await self._uow.users.create_with_unique_username(
            username=credentials.username, password_hash=password_hash
        )
        return await self._create_session(user.id)

    async def login(self, credentials: CredentialsRequest) -> SessionTokens:
        user = await self._uow.users.find_by_username(credentials.username)
        password = credentials.password.get_secret_value()
        if user is None or user.password_hash is None:
            await hash_password(password)
            raise AuthenticationError
        if not await verify_password(password, user.password_hash):
            raise AuthenticationError
        return await self._create_session(user.id)

    async def get_current_user(self, user_id: UUID) -> UserResponse:
        user = await self._uow.users.find_by_id(user_id)
        if user is None:
            raise AuthenticationError
        return UserResponse.model_validate(user)

    async def login_with_github(self, profile: GitHubProfile) -> SecretStr:
        user = await self._uow.users.get_or_create_by_github_user_id(
            github_user_id=profile.id, username=f"github:{profile.id}"
        )
        refresh_token = await self._create_refresh_token(user.id)
        await self._uow.commit()
        return refresh_token

    async def refresh(self, refresh_token: str) -> SessionTokens:
        token = await self._uow.refresh_tokens.find_by_hash_for_update(
            hash_refresh_token(refresh_token)
        )
        now = datetime.now(UTC)
        if token is None or token.revoked_at is not None or token.expires_at <= now:
            raise AuthenticationError
        await self._uow.refresh_tokens.revoke(token.id, revoked_at=now)
        return await self._create_session(token.user_id)

    async def logout(self, refresh_token: str) -> None:
        token = await self._uow.refresh_tokens.find_by_hash_for_update(
            hash_refresh_token(refresh_token)
        )
        if token is None:
            raise AuthenticationError
        await self._uow.refresh_tokens.revoke(token.id, revoked_at=datetime.now(UTC))
        await self._uow.commit()

    async def _create_refresh_token(self, user_id: UUID) -> SecretStr:
        refresh_token = generate_refresh_token()
        await self._uow.refresh_tokens.create(
            user_id=user_id,
            token_hash=hash_refresh_token(refresh_token),
            expires_at=datetime.now(UTC)
            + timedelta(seconds=self._settings.refresh_token_ttl_seconds),
        )
        return SecretStr(refresh_token)

    async def _create_session(self, user_id: UUID) -> SessionTokens:
        refresh_token = await self._create_refresh_token(user_id)
        access_token = await self._jwt_manager.create_access_token(user_id)
        tokens = SessionTokens(
            access_token=access_token,
            refresh_token=refresh_token,
            expires_in=self._jwt_manager.access_token_ttl_seconds,
        )
        await self._uow.commit()
        return tokens
