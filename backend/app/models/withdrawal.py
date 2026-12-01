"""USDT withdrawals. The amount leaves the account when the client asks, so it can't be traded or
asked for twice. A person then pays it from the company's own wallet and records the transaction,
or rejects the request and the amount goes back. KT5 never sends funds itself."""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import BigInteger, CheckConstraint, DateTime, ForeignKey, Identity, Index, String, func, text
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import MONEY, Base, enum_col
from app.models.enums import CryptoNetwork, WithdrawalStatus


class WithdrawalRequest(Base):
    __tablename__ = "withdrawal_requests"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"), nullable=False)
    # empty since withdrawals leave from the main wallet; older requests were taken from an account
    account_login: Mapped[int | None] = mapped_column(ForeignKey("trading_accounts.login", ondelete="RESTRICT"))
    request_id: Mapped[str] = mapped_column(String(64), nullable=False)  # the client's: a retry asks only once
    network: Mapped[CryptoNetwork] = mapped_column(enum_col(CryptoNetwork), nullable=False)
    address: Mapped[str] = mapped_column(String(64), nullable=False)  # where the client wants to be paid
    amount: Mapped[Decimal] = mapped_column(MONEY, nullable=False)  # USD = USDT
    status: Mapped[WithdrawalStatus] = mapped_column(enum_col(WithdrawalStatus), nullable=False,
                                                     default=WithdrawalStatus.PENDING)
    tx_hash: Mapped[str | None] = mapped_column(String(80))  # the payment, once made
    comment: Mapped[str | None] = mapped_column(String(180))
    entry_id: Mapped[int | None] = mapped_column(ForeignKey("journal_entries.id"))  # the debit
    refund_entry_id: Mapped[int | None] = mapped_column(ForeignKey("journal_entries.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    decided_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))

    __table_args__ = (
        CheckConstraint("amount > 0", name="positive_amount"),
        Index("uq_withdrawal_requests_request", "user_id", "request_id", unique=True),
        # one payment settles one request
        Index("uq_withdrawal_requests_tx", "network", "tx_hash", unique=True,
              postgresql_where=text("tx_hash IS NOT NULL")),
        Index("ix_withdrawal_requests_user", "user_id", "id"),
        Index("ix_withdrawal_requests_status", "status", "id"),
    )
