"""Orders / Deals / Positions — strict MT5 tripartite separation, HEDGING mode.

* ORDER    = a request (market or pending). Lifecycle in `state`.
* DEAL     = an execution event (immutable, trigger-enforced).
* POSITION = live exposure. One ticket per opening fill. Multiple BUY and SELL
             positions on the same (account, instrument) coexist; there is
             intentionally NO unique constraint on (account_login, instrument_id).
"""

from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Identity,
    Index,
    Integer,
    String,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import MONEY, POINTS, PRICE, VOLUME, Base, enum_col
from app.models.enums import (
    DealEntry,
    OrderAction,
    OrderState,
    OrderTimeInForce,
    OrderType,
    PositionEventType,
    PositionStatus,
    Side,
    TradeReason,
)

_PENDING_TYPES_SQL = "('BUY_LIMIT','SELL_LIMIT','BUY_STOP','SELL_STOP')"


class Order(Base):
    __tablename__ = "orders"

    ticket: Mapped[int] = mapped_column(BigInteger, Identity(start=50_000_001), primary_key=True)
    account_login: Mapped[int] = mapped_column(
        ForeignKey("trading_accounts.login", ondelete="RESTRICT"), nullable=False
    )
    instrument_id: Mapped[int] = mapped_column(ForeignKey("instruments.id"), nullable=False)
    order_type: Mapped[OrderType] = mapped_column(enum_col(OrderType), nullable=False)
    action: Mapped[OrderAction] = mapped_column(enum_col(OrderAction), nullable=False)
    state: Mapped[OrderState] = mapped_column(enum_col(OrderState), nullable=False)
    reason: Mapped[TradeReason] = mapped_column(enum_col(TradeReason), nullable=False)
    time_in_force: Mapped[OrderTimeInForce] = mapped_column(
        enum_col(OrderTimeInForce), nullable=False, default=OrderTimeInForce.GTC
    )
    expiration_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    volume_initial: Mapped[Decimal] = mapped_column(VOLUME, nullable=False)
    volume_current: Mapped[Decimal] = mapped_column(VOLUME, nullable=False)  # unfilled remainder

    price_trigger: Mapped[Decimal | None] = mapped_column(PRICE)  # pending orders only
    price_requested: Mapped[Decimal | None] = mapped_column(PRICE)  # price the client saw
    price_fill: Mapped[Decimal | None] = mapped_column(PRICE)  # VWAP of resulting deals
    deviation_points: Mapped[int | None] = mapped_column(Integer)  # max accepted slippage
    sl: Mapped[Decimal | None] = mapped_column(PRICE)
    tp: Mapped[Decimal | None] = mapped_column(PRICE)

    # CLOSE orders target exactly one position ticket (hedging: never netted)
    position_ticket: Mapped[int | None] = mapped_column(
        ForeignKey("positions.ticket", ondelete="RESTRICT", use_alter=True,
                   name="fk_orders_position_ticket_positions")
    )

    # idempotency: same client_request_id on the same account => same order
    client_request_id: Mapped[str | None] = mapped_column(String(64))
    reject_code: Mapped[str | None] = mapped_column(String(48))
    reject_message: Mapped[str | None] = mapped_column(String(255))
    comment: Mapped[str | None] = mapped_column(String(64))
    created_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id")
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    triggered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    done_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )

    __table_args__ = (
        UniqueConstraint("account_login", "client_request_id"),
        CheckConstraint("volume_initial > 0", name="volume_initial_pos"),
        CheckConstraint("volume_current >= 0 AND volume_current <= volume_initial", name="volume_current"),
        CheckConstraint(
            f"(order_type IN {_PENDING_TYPES_SQL}) = (price_trigger IS NOT NULL)",
            name="pending_trigger",
        ),
        CheckConstraint(
            f"order_type NOT IN {_PENDING_TYPES_SQL} OR action = 'OPEN'", name="pending_opens_only"
        ),
        CheckConstraint("(action = 'CLOSE') = (position_ticket IS NOT NULL)", name="close_targets_position"),
        CheckConstraint(
            "time_in_force <> 'SPECIFIED' OR expiration_at IS NOT NULL", name="expiration_required"
        ),
        CheckConstraint("price_trigger IS NULL OR price_trigger > 0", name="trigger_pos"),
        CheckConstraint("sl IS NULL OR sl > 0", name="sl_pos"),
        CheckConstraint("tp IS NULL OR tp > 0", name="tp_pos"),
        Index("ix_orders_account_created", "account_login", "created_at"),
        # hot path for the pending-order trigger worker
        Index(
            "ix_orders_active_pending",
            "instrument_id",
            "order_type",
            "price_trigger",
            postgresql_where=text("state = 'PLACED'"),
        ),
    )


class Position(Base):
    __tablename__ = "positions"

    ticket: Mapped[int] = mapped_column(BigInteger, Identity(start=80_000_001), primary_key=True)
    account_login: Mapped[int] = mapped_column(
        ForeignKey("trading_accounts.login", ondelete="RESTRICT"), nullable=False
    )
    instrument_id: Mapped[int] = mapped_column(ForeignKey("instruments.id"), nullable=False)
    side: Mapped[Side] = mapped_column(enum_col(Side), nullable=False)
    status: Mapped[PositionStatus] = mapped_column(
        enum_col(PositionStatus), nullable=False, default=PositionStatus.OPEN
    )
    volume_initial: Mapped[Decimal] = mapped_column(VOLUME, nullable=False)
    volume: Mapped[Decimal] = mapped_column(VOLUME, nullable=False)  # remaining open lots
    price_open: Mapped[Decimal] = mapped_column(PRICE, nullable=False)
    sl: Mapped[Decimal | None] = mapped_column(PRICE)
    tp: Mapped[Decimal | None] = mapped_column(PRICE)
    # margin held for this ticket in ACCOUNT currency (recomputed on partial close)
    margin: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    # running totals for this ticket, account currency
    commission: Mapped[Decimal] = mapped_column(MONEY, nullable=False, default=Decimal("0"))
    swap: Mapped[Decimal] = mapped_column(MONEY, nullable=False, default=Decimal("0"))
    realized_profit: Mapped[Decimal] = mapped_column(MONEY, nullable=False, default=Decimal("0"))
    price_close: Mapped[Decimal | None] = mapped_column(PRICE)  # VWAP of OUT deals
    opening_order_ticket: Mapped[int] = mapped_column(
        ForeignKey("orders.ticket", ondelete="RESTRICT"), nullable=False, unique=True
    )
    close_reason: Mapped[TradeReason | None] = mapped_column(enum_col(TradeReason, "close_reason"))
    comment: Mapped[str | None] = mapped_column(String(64))
    version: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    opened_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )

    __mapper_args__ = {"version_id_col": version}

    __table_args__ = (
        CheckConstraint("volume_initial > 0", name="volume_initial_pos"),
        CheckConstraint("volume >= 0 AND volume <= volume_initial", name="volume_range"),
        CheckConstraint("price_open > 0", name="price_open_pos"),
        CheckConstraint("margin >= 0", name="margin_nonneg"),
        CheckConstraint("(status = 'OPEN') = (volume > 0)", name="open_has_volume"),
        CheckConstraint("(status = 'CLOSED') = (closed_at IS NOT NULL)", name="closed_at"),
        CheckConstraint("sl IS NULL OR sl > 0", name="sl_pos"),
        CheckConstraint("tp IS NULL OR tp > 0", name="tp_pos"),
        # NOTE: deliberately NO UNIQUE(account_login, instrument_id) — hedging mode.
        Index("ix_positions_account_status", "account_login", "status"),
        Index("ix_positions_open_by_instrument", "instrument_id",
              postgresql_where=text("status = 'OPEN'")),
        Index("ix_positions_account_closed_at", "account_login", "closed_at"),
    )


class Deal(Base):
    """Immutable execution record. UPDATE/DELETE blocked by trigger."""

    __tablename__ = "deals"

    ticket: Mapped[int] = mapped_column(BigInteger, Identity(start=30_000_001), primary_key=True)
    order_ticket: Mapped[int] = mapped_column(
        ForeignKey("orders.ticket", ondelete="RESTRICT"), nullable=False
    )
    position_ticket: Mapped[int] = mapped_column(
        ForeignKey("positions.ticket", ondelete="RESTRICT"), nullable=False
    )
    account_login: Mapped[int] = mapped_column(
        ForeignKey("trading_accounts.login", ondelete="RESTRICT"), nullable=False
    )
    instrument_id: Mapped[int] = mapped_column(ForeignKey("instruments.id"), nullable=False)
    side: Mapped[Side] = mapped_column(enum_col(Side), nullable=False)  # direction of this deal
    entry: Mapped[DealEntry] = mapped_column(enum_col(DealEntry), nullable=False)
    reason: Mapped[TradeReason] = mapped_column(enum_col(TradeReason), nullable=False)
    volume: Mapped[Decimal] = mapped_column(VOLUME, nullable=False)
    price: Mapped[Decimal] = mapped_column(PRICE, nullable=False)

    # slippage = (price - price_requested) signed so that POSITIVE = adverse to client
    price_requested: Mapped[Decimal | None] = mapped_column(PRICE)
    slippage_points: Mapped[Decimal | None] = mapped_column(POINTS)

    # quote snapshot used for the fill (post-markup) + raw feed reference
    quote_bid: Mapped[Decimal] = mapped_column(PRICE, nullable=False)
    quote_ask: Mapped[Decimal] = mapped_column(PRICE, nullable=False)
    quote_sequence: Mapped[int] = mapped_column(BigInteger, nullable=False)
    quote_source_ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    # money, account currency
    profit: Mapped[Decimal] = mapped_column(MONEY, nullable=False, default=Decimal("0"))
    commission: Mapped[Decimal] = mapped_column(MONEY, nullable=False, default=Decimal("0"))
    swap: Mapped[Decimal] = mapped_column(MONEY, nullable=False, default=Decimal("0"))
    # profit_currency -> account currency rate used for `profit`
    conversion_rate: Mapped[Decimal] = mapped_column(PRICE, nullable=False, default=Decimal("1"))
    journal_entry_id: Mapped[int | None] = mapped_column(ForeignKey("journal_entries.id"))
    comment: Mapped[str | None] = mapped_column(String(64))
    executed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    __table_args__ = (
        CheckConstraint("volume > 0", name="volume_pos"),
        CheckConstraint("price > 0", name="price_pos"),
        CheckConstraint("quote_bid > 0 AND quote_ask >= quote_bid", name="quote"),
        CheckConstraint("entry <> 'IN' OR profit = 0", name="in_has_no_profit"),
        CheckConstraint("conversion_rate > 0", name="conversion_rate_pos"),
        Index("ix_deals_account_executed", "account_login", "executed_at"),
        Index("ix_deals_position", "position_ticket"),
        Index("ix_deals_order", "order_ticket"),
    )


class SwapCharge(Base):
    """One overnight swap accrual per position per rollover day. The primary key makes the
    nightly job idempotent: a rerun can never charge the same night twice."""

    __tablename__ = "swap_charges"

    position_ticket: Mapped[int] = mapped_column(
        ForeignKey("positions.ticket", ondelete="RESTRICT"), primary_key=True
    )
    rollover_date: Mapped[date] = mapped_column(Date, primary_key=True)
    days: Mapped[int] = mapped_column(Integer, nullable=False)  # 3 on the triple-swap day
    amount: Mapped[Decimal] = mapped_column(MONEY, nullable=False)  # account currency, client's view
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    __table_args__ = (CheckConstraint("days BETWEEN 1 AND 7", name="days_range"),)


class PositionEvent(Base):
    """Append-only lifecycle log of a position (SL/TP edits, partial closes, swaps)."""

    __tablename__ = "position_events"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    position_ticket: Mapped[int] = mapped_column(
        ForeignKey("positions.ticket", ondelete="RESTRICT"), nullable=False
    )
    event_type: Mapped[PositionEventType] = mapped_column(enum_col(PositionEventType), nullable=False)
    deal_ticket: Mapped[int | None] = mapped_column(ForeignKey("deals.ticket"))
    old_values: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    new_values: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    reason: Mapped[TradeReason] = mapped_column(enum_col(TradeReason), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    __table_args__ = (Index("ix_position_events_position", "position_ticket", "created_at"),)
