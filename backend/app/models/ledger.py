"""Immutable double-entry ledger.

Database-enforced invariants (see migration 0001 triggers):
  1. journal_entries / journal_lines are append-only (UPDATE/DELETE raise).
  2. Every journal entry balances: SUM(debit) = SUM(credit) per currency,
     with >= 2 lines (deferred constraint trigger, checked at COMMIT).
  3. A line's currency must equal its ledger account's currency.
  4. trading_accounts.balance/credit are projections of CLIENT_BALANCE /
     CLIENT_CREDIT lines, updated ONLY by the posting trigger; direct
     UPDATEs (and non-zero INSERTs) raise.

Corrections are made with a new REVERSAL entry (reverses_entry_id), never edits.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Identity,
    Index,
    String,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import MONEY, Base, CreatedAtMixin, enum_col
from app.models.enums import Currency, JournalEntryType, LedgerKind, LedgerPurpose


class LedgerAccount(CreatedAtMixin, Base):
    __tablename__ = "ledger_accounts"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    code: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    kind: Mapped[LedgerKind] = mapped_column(enum_col(LedgerKind), nullable=False)
    purpose: Mapped[LedgerPurpose] = mapped_column(enum_col(LedgerPurpose), nullable=False)
    currency: Mapped[Currency] = mapped_column(enum_col(Currency), nullable=False)
    trading_account_login: Mapped[int | None] = mapped_column(
        ForeignKey("trading_accounts.login", ondelete="RESTRICT")
    )
    wallet_number: Mapped[int | None] = mapped_column(ForeignKey("wallets.number", ondelete="RESTRICT"))
    # No stored balance here on purpose: house accounts are touched by every
    # trade, and a running total would serialise the whole platform on one row.
    # Balances come from view v_ledger_account_balances (normal-side sign:
    # ASSET/EXPENSE = debit - credit; others = credit - debit).

    __table_args__ = (
        CheckConstraint(
            "(purpose IN ('CLIENT_BALANCE','CLIENT_CREDIT')) = (trading_account_login IS NOT NULL)",
            name="client_accounts_linked",
        ),
        CheckConstraint("(purpose IN ('CLIENT_WALLET','WALLET_CREDIT')) = (wallet_number IS NOT NULL)",
                        name="wallet_linked"),
        Index("uq_ledger_accounts_wallet", "wallet_number", "purpose", unique=True,
              postgresql_where=text("wallet_number IS NOT NULL")),
        # one CLIENT_BALANCE and one CLIENT_CREDIT ledger per trading account
        Index(
            "uq_ledger_accounts_client_purpose",
            "trading_account_login",
            "purpose",
            unique=True,
            postgresql_where=text("trading_account_login IS NOT NULL"),
        ),
        # one house account per (purpose, currency)
        Index(
            "uq_ledger_accounts_house_purpose_currency",
            "purpose",
            "currency",
            unique=True,
            postgresql_where=text("trading_account_login IS NULL AND wallet_number IS NULL"),
        ),
    )


class JournalEntry(Base):
    __tablename__ = "journal_entries"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    entry_type: Mapped[JournalEntryType] = mapped_column(enum_col(JournalEntryType), nullable=False)
    trading_account_login: Mapped[int | None] = mapped_column(
        ForeignKey("trading_accounts.login", ondelete="RESTRICT")
    )
    # what caused it: DEAL:<ticket>, POSITION:<ticket>, PAYMENT:<id>, ADMIN:<audit id> ...
    reference_type: Mapped[str | None] = mapped_column(String(32))
    reference_id: Mapped[str | None] = mapped_column(String(64))
    idempotency_key: Mapped[str] = mapped_column(String(128), nullable=False, unique=True)
    description: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    reverses_entry_id: Mapped[int | None] = mapped_column(
        ForeignKey("journal_entries.id", ondelete="RESTRICT"), unique=True
    )
    created_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id")
    )
    posted_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    lines: Mapped[list[JournalLine]] = relationship(back_populates="entry")

    __table_args__ = (
        Index("ix_journal_entries_account_posted", "trading_account_login", "posted_at"),
        Index("ix_journal_entries_reference", "reference_type", "reference_id"),
    )


class JournalLine(Base):
    __tablename__ = "journal_lines"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    entry_id: Mapped[int] = mapped_column(
        ForeignKey("journal_entries.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    ledger_account_id: Mapped[int] = mapped_column(
        ForeignKey("ledger_accounts.id", ondelete="RESTRICT"), nullable=False
    )
    currency: Mapped[Currency] = mapped_column(enum_col(Currency), nullable=False)
    debit: Mapped[Decimal] = mapped_column(MONEY, nullable=False, default=Decimal("0"))
    credit: Mapped[Decimal] = mapped_column(MONEY, nullable=False, default=Decimal("0"))

    entry: Mapped[JournalEntry] = relationship(back_populates="lines")

    __table_args__ = (
        CheckConstraint(
            "debit >= 0 AND credit >= 0 AND ((debit > 0) <> (credit > 0))",
            name="one_sided_positive",
        ),
        Index("ix_journal_lines_ledger_account", "ledger_account_id", "id"),
    )
