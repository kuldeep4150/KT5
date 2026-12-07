from __future__ import annotations

import uuid
from decimal import Decimal

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    ForeignKey,
    Identity,
    Index,
    Integer,
    SmallInteger,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import MONEY, RATIO, Base, TimestampMixin, enum_col
from app.models.enums import AccountStatus, AccountType, Currency

# Account type <-> currency is fixed: STANDARD=USD, CENT=USC.
_TYPE_CURRENCY_CHECK = (
    "(account_type = 'STANDARD' AND currency = 'USD') OR (account_type = 'CENT' AND currency = 'USC')"
)


class AccountGroup(TimestampMixin, Base):
    """Trading conditions template (MT5 'group'). Accounts inherit from it."""

    __tablename__ = "account_groups"

    id: Mapped[int] = mapped_column(Integer, Identity(), primary_key=True)
    name: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    account_type: Mapped[AccountType] = mapped_column(enum_col(AccountType), nullable=False)
    currency: Mapped[Currency] = mapped_column(enum_col(Currency), nullable=False)
    default_leverage: Mapped[int] = mapped_column(Integer, nullable=False, default=100)
    max_leverage: Mapped[int] = mapped_column(Integer, nullable=False, default=500)
    margin_call_level: Mapped[Decimal] = mapped_column(RATIO, nullable=False, default=Decimal("100"))
    stop_out_level: Mapped[Decimal] = mapped_column(RATIO, nullable=False, default=Decimal("50"))
    # commission per 1.0 lot, charged when a position OPENS, in account currency
    commission_per_lot: Mapped[Decimal] = mapped_column(MONEY, nullable=False, default=Decimal("0"))
    # size of one lot in standard lots (cent accounts: 0.01, so 1 lot of EURUSD is 1,000 units).
    # Positions are booked against it: fixed once set, not editable in the back office.
    lot_multiplier: Mapped[Decimal] = mapped_column(RATIO, nullable=False, default=Decimal("1"),
                                                    server_default=text("1"))
    negative_balance_protection: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    # after a stop-out leaves the balance negative: remove bonus credit before the house
    # absorbs the loss, so the client can't keep trading on house money (broker policy)
    forfeit_credit_on_stop_out: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("true")
    )
    # a client may close (or part-close) a trade only this many seconds after it was opened;
    # stop-loss, take-profit, stop-out and back-office closes are never held back
    min_close_seconds: Mapped[int] = mapped_column(Integer, nullable=False, default=300, server_default=text("300"))
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)

    __table_args__ = (
        CheckConstraint("min_close_seconds BETWEEN 0 AND 86400", name="min_close_seconds"),
        CheckConstraint(_TYPE_CURRENCY_CHECK, name="type_currency"),
        CheckConstraint("default_leverage BETWEEN 1 AND max_leverage", name="default_leverage"),
        CheckConstraint("max_leverage BETWEEN 1 AND 3000", name="max_leverage"),
        CheckConstraint(
            "stop_out_level >= 0 AND stop_out_level < margin_call_level", name="margin_levels"
        ),
        CheckConstraint("commission_per_lot >= 0", name="commission_nonneg"),
        CheckConstraint("lot_multiplier > 0", name="lot_multiplier"),
    )


class LeverageTier(Base):
    """Dynamic leverage: effective leverage drops as an account's notional
    exposure (USD) on an instrument grows. instrument_id NULL = all symbols.
    The effective leverage is min(account.leverage, matching tier.max_leverage).
    """

    __tablename__ = "leverage_tiers"

    id: Mapped[int] = mapped_column(Integer, Identity(), primary_key=True)
    group_id: Mapped[int] = mapped_column(
        ForeignKey("account_groups.id", ondelete="CASCADE"), nullable=False
    )
    instrument_id: Mapped[int | None] = mapped_column(
        ForeignKey("instruments.id", ondelete="CASCADE")
    )
    notional_from_usd: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    max_leverage: Mapped[int] = mapped_column(Integer, nullable=False)

    __table_args__ = (
        # instrument_id NULL = "all symbols"; without NULLS NOT DISTINCT, duplicate
        # global tiers at the same threshold would be allowed
        UniqueConstraint(
            "group_id", "instrument_id", "notional_from_usd", postgresql_nulls_not_distinct=True
        ),
        CheckConstraint("notional_from_usd >= 0", name="notional_nonneg"),
        CheckConstraint("max_leverage >= 1", name="leverage_pos"),
    )


class TradingAccount(TimestampMixin, Base):
    """A trading account. `login` is the public account number.

    `balance` and `credit` are READ-ONLY projections of the double-entry
    ledger. They are maintained exclusively by the `kt5_ledger_apply_line`
    trigger; a guard trigger rejects any direct UPDATE of these columns.
    Because the trigger changes them behind the ORM's back, a loaded
    TradingAccount is stale after a posting: call
    `await session.refresh(account, ["balance", "credit", "version"])` before
    using the values. Never assign them in Python (the flush would be rejected).

    The trading engine serializes all money-affecting work on an account by
    `SELECT ... FROM trading_accounts WHERE login = :l FOR UPDATE`.
    """

    __tablename__ = "trading_accounts"

    login: Mapped[int] = mapped_column(
        BigInteger, Identity(start=1_000_001), primary_key=True
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    group_id: Mapped[int] = mapped_column(
        ForeignKey("account_groups.id", ondelete="RESTRICT"), nullable=False
    )
    account_type: Mapped[AccountType] = mapped_column(enum_col(AccountType), nullable=False)
    currency: Mapped[Currency] = mapped_column(enum_col(Currency), nullable=False)
    leverage: Mapped[int] = mapped_column(Integer, nullable=False)
    # this client's own commission per lot; empty = the group's (a symbol's own setting wins over both)
    commission_per_lot: Mapped[Decimal | None] = mapped_column(MONEY)
    status: Mapped[AccountStatus] = mapped_column(
        enum_col(AccountStatus), nullable=False, default=AccountStatus.ACTIVE
    )
    trade_allowed: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    is_demo: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    # ledger projections (trigger-maintained, see docstring)
    balance: Mapped[Decimal] = mapped_column(
        MONEY, nullable=False, default=Decimal("0"), server_default=text("0")
    )
    credit: Mapped[Decimal] = mapped_column(
        MONEY, nullable=False, default=Decimal("0"), server_default=text("0")
    )
    # bumped on every engine mutation; used for cache invalidation / optimistic reads
    version: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    margin_call_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    digits_display: Mapped[int] = mapped_column(SmallInteger, nullable=False, default=2)
    comment: Mapped[str | None] = mapped_column(String(255))

    user: Mapped[User] = relationship(back_populates="accounts")  # noqa: F821
    group: Mapped[AccountGroup] = relationship()

    __table_args__ = (
        CheckConstraint("commission_per_lot >= 0", name="account_commission_nonneg"),
        CheckConstraint(_TYPE_CURRENCY_CHECK, name="type_currency"),
        CheckConstraint("leverage BETWEEN 1 AND 3000", name="leverage_range"),
        CheckConstraint("credit >= 0", name="credit_nonneg"),
        Index("ix_trading_accounts_status", "status"),
    )
