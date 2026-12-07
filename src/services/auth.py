from datetime import UTC, datetime, timedelta

from core.config import AuthSettings
from db.uow import UnitOfWork
from schemas.auth import CredentialsRequest, SessionTokens
from utils.passwords import hash_password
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
        refresh_token = generate_refresh_token()
        await self._uow.refresh_tokens.create(
            user_id=user.id,
            token_hash=hash_refresh_token(refresh_token),
            expires_at=datetime.now(UTC)
            + timedelta(seconds=self._settings.refresh_token_ttl_seconds),
        )
        access_token = await self._jwt_manager.create_access_token(user.id)
        tokens = SessionTokens(
            access_token=access_token,
            refresh_token=refresh_token,
            expires_in=self._jwt_manager.access_token_ttl_seconds,
        )
        await self._uow.commit()
        return tokens
