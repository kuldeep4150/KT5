from __future__ import annotations

import secrets
import uuid
from datetime import datetime

from sqlalchemy import CHAR, BigInteger, Boolean, DateTime, ForeignKey, Index, SmallInteger, String, func, text
from sqlalchemy.dialects.postgresql import INET, JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, TimestampMixin, enum_col
from app.models.enums import KycStatus, UserRole, UserStatus

_CODE_LETTERS = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # no 0/O/1/I, easy to read out


def new_referral_code() -> str:
    return "".join(secrets.choice(_CODE_LETTERS) for _ in range(8))


class User(TimestampMixin, Base):
    __tablename__ = "users"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    email: Mapped[str] = mapped_column(String(320), nullable=False)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    full_name: Mapped[str] = mapped_column(String(200), nullable=False)
    phone: Mapped[str | None] = mapped_column(String(32))
    country: Mapped[str | None] = mapped_column(CHAR(2))  # ISO-3166 alpha-2
    role: Mapped[UserRole] = mapped_column(enum_col(UserRole), nullable=False, default=UserRole.CLIENT)
    status: Mapped[UserStatus] = mapped_column(
        enum_col(UserStatus), nullable=False, default=UserStatus.PENDING
    )
    kyc_status: Mapped[KycStatus] = mapped_column(
        enum_col(KycStatus), nullable=False, default=KycStatus.NONE
    )
    # two-step sign-in (services/mfa.py); the key is encrypted, recovery codes are stored hashed
    mfa_secret_enc: Mapped[str | None] = mapped_column(String(255))
    mfa_enabled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    mfa_last_counter: Mapped[int | None] = mapped_column(BigInteger)
    mfa_recovery_hashes: Mapped[list[str] | None] = mapped_column(JSONB(none_as_null=True))
    mfa_failures: Mapped[int] = mapped_column(SmallInteger, nullable=False, default=0, server_default=text("0"))
    mfa_locked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # waiting for the emailed code (services/verification.py): such a user cannot sign in yet
    email_pending: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=text("false"))
    email_verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    # this user's own referral code, and who referred them (set once, when they register)
    referral_code: Mapped[str] = mapped_column(String(16), nullable=False, unique=True, default=new_referral_code)
    referred_by_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), index=True)

    # the client's own number, used to sign in as an alternative to the email
    client_id: Mapped[int] = mapped_column(BigInteger, nullable=False, unique=True,
                                           server_default=text("nextval('client_id_seq')"))
    # IDs created in the back office: who made it, and the one-time code that lets the client set a password
    # the sub-broker (ADMIN) this client belongs to; empty = the company's own client (SUPERADMIN only)
    owner_admin_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), index=True)
    created_by_admin_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    activation_hash: Mapped[str | None] = mapped_column(CHAR(64))
    activation_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    activated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    accounts: Mapped[list[TradingAccount]] = relationship(back_populates="user")  # noqa: F821

    @property
    def mfa_enabled(self) -> bool:
        return self.mfa_enabled_at is not None

    __table_args__ = (
        # case-insensitive uniqueness on email
        Index("uq_users_email_lower", func.lower(email), unique=True),
    )


class RefreshToken(Base):
    """Opaque refresh tokens (only the SHA-256 hash is stored).

    Rotation: every use issues a new token in the same `family_id` and revokes
    the old one. Re-use of a revoked token revokes the whole family.
    """

    __tablename__ = "refresh_tokens"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    family_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False, index=True)
    token_hash: Mapped[str] = mapped_column(CHAR(64), nullable=False, unique=True)
    issued_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    replaced_by_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("refresh_tokens.id", ondelete="SET NULL")
    )
    user_agent: Mapped[str | None] = mapped_column(String(512))
    ip_address: Mapped[str | None] = mapped_column(INET)
