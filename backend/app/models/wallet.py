"""A client's main wallet: one per user, in USD, with its own number.

Money enters (deposits) and leaves (withdrawals) only here; the client moves it to a trading
account and back. The balance is the sum of the wallet's ledger lines: there is no stored figure
to drift. Rows are locked (FOR UPDATE) so movements on one wallet happen one at a time."""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import BigInteger, DateTime, ForeignKey, Identity, func
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class Wallet(Base):
    __tablename__ = "wallets"

    number: Mapped[int] = mapped_column(BigInteger, Identity(start=70_000_001), primary_key=True)
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"), nullable=False, unique=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
