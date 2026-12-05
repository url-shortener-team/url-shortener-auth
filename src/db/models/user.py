from sqlalchemy import BigInteger, CheckConstraint, Index, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column

from db.models.base import Base


class User(Base):
    __tablename__ = "users"
    username: Mapped[str] = mapped_column(String(64))
    password_hash: Mapped[str | None] = mapped_column(Text)
    github_user_id: Mapped[int | None] = mapped_column(BigInteger, unique=True)

    __table_args__ = (
        CheckConstraint(
            "password_hash IS NOT NULL OR github_user_id IS NOT NULL",
            name="credentials_required",
        ),
        Index("uq_users_username_ci", func.lower(username), unique=True),
    )
