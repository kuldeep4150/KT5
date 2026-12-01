"""USDT deposits. The wallet addresses are set by the back office; a client who has sent money
reports the transaction, and a person checks it on the blockchain before anything is credited.
KT5 holds no private keys and never moves funds."""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Identity,
    Index,
    String,
    Text,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import MONEY, Base, enum_col
from app.models.enums import CryptoNetwork, DepositStatus


class DepositWallet(Base):
    """Where clients send USDT: one address per network."""

    __tablename__ = "deposit_wallets"

    network: Mapped[CryptoNetwork] = mapped_column(enum_col(CryptoNetwork), primary_key=True)
    address: Mapped[str] = mapped_column(String(64), nullable=False)
    qr_image: Mapped[str | None] = mapped_column(Text)  # the wallet's QR picture, as a data URL
    min_amount: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    updated_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)

    __table_args__ = (CheckConstraint("min_amount > 0", name="positive_minimum"),)


class DepositRequest(Base):
    __tablename__ = "deposit_requests"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"), nullable=False)
    # empty since deposits arrive in the main wallet; older requests name the account they were made for
    account_login: Mapped[int | None] = mapped_column(ForeignKey("trading_accounts.login", ondelete="RESTRICT"))
    network: Mapped[CryptoNetwork] = mapped_column(enum_col(CryptoNetwork), nullable=False)
    address: Mapped[str] = mapped_column(String(64), nullable=False)  # the address the client says they paid
    tx_hash: Mapped[str] = mapped_column(String(80), nullable=False)  # normalised (lower case)
    amount_claimed: Mapped[Decimal] = mapped_column(MONEY, nullable=False)  # USDT
    status: Mapped[DepositStatus] = mapped_column(enum_col(DepositStatus), nullable=False,
                                                  default=DepositStatus.PENDING)
    amount_credited: Mapped[Decimal | None] = mapped_column(MONEY)  # USD, set on approval
    comment: Mapped[str | None] = mapped_column(String(180))  # the reviewer's reason
    entry_id: Mapped[int | None] = mapped_column(ForeignKey("journal_entries.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    decided_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))

    __table_args__ = (
        CheckConstraint("amount_claimed > 0", name="positive_amount"),
        # one blockchain transaction can be waiting or credited only once; a rejected one may be sent again
        Index("uq_deposit_requests_tx", "network", "tx_hash", unique=True,
              postgresql_where=text("status <> 'REJECTED'")),
        Index("ix_deposit_requests_user", "user_id", "id"),
        Index("ix_deposit_requests_status", "status", "id"),
    )
