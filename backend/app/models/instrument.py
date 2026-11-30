from __future__ import annotations

from datetime import time
from decimal import Decimal

from sqlalchemy import (
    CHAR,
    Boolean,
    CheckConstraint,
    ForeignKey,
    Identity,
    Integer,
    SmallInteger,
    String,
    Time,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import MONEY, POINTS, PRICE, RATIO, VOLUME, Base, TimestampMixin, enum_col
from app.models.enums import AssetClass, MarginCalcMode, SwapMode, SymbolTradeMode


class Instrument(TimestampMixin, Base):
    """Symbol specification. Seeded by admin; bridge SYMBOL_SPEC packets may
    update digits/contract_size but never commercial settings (markup, swaps)."""

    __tablename__ = "instruments"

    id: Mapped[int] = mapped_column(Integer, Identity(), primary_key=True)
    symbol: Mapped[str] = mapped_column(String(32), nullable=False, unique=True)
    source_symbol: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    description: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    asset_class: Mapped[AssetClass] = mapped_column(enum_col(AssetClass), nullable=False)
    base_currency: Mapped[str] = mapped_column(CHAR(3), nullable=False)
    profit_currency: Mapped[str] = mapped_column(CHAR(3), nullable=False)
    margin_currency: Mapped[str] = mapped_column(CHAR(3), nullable=False)

    digits: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    point: Mapped[Decimal] = mapped_column(PRICE, nullable=False)  # 10^-digits
    tick_size: Mapped[Decimal] = mapped_column(PRICE, nullable=False)
    contract_size: Mapped[Decimal] = mapped_column(PRICE, nullable=False)

    volume_min: Mapped[Decimal] = mapped_column(VOLUME, nullable=False, default=Decimal("0.01"))
    volume_max: Mapped[Decimal] = mapped_column(VOLUME, nullable=False, default=Decimal("100"))
    volume_step: Mapped[Decimal] = mapped_column(VOLUME, nullable=False, default=Decimal("0.01"))

    margin_calc_mode: Mapped[MarginCalcMode] = mapped_column(enum_col(MarginCalcMode), nullable=False)
    margin_rate: Mapped[Decimal] = mapped_column(RATIO, nullable=False, default=Decimal("1"))

    # broker spread markup applied on top of raw bridge quote (half each side)
    spread_markup_points: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    min_spread_points: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    stops_level_points: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    freeze_level_points: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    max_deviation_points: Mapped[int] = mapped_column(Integer, nullable=False, default=50)

    swap_mode: Mapped[SwapMode] = mapped_column(enum_col(SwapMode), nullable=False, default=SwapMode.POINTS)
    swap_long: Mapped[Decimal] = mapped_column(POINTS, nullable=False, default=Decimal("0"))
    swap_short: Mapped[Decimal] = mapped_column(POINTS, nullable=False, default=Decimal("0"))
    # ISO weekday charged three times (3 = Wed); 0 = none: every night of the week is charged once
    triple_swap_day: Mapped[int] = mapped_column(SmallInteger, nullable=False, default=3)

    trade_mode: Mapped[SymbolTradeMode] = mapped_column(
        enum_col(SymbolTradeMode), nullable=False, default=SymbolTradeMode.FULL
    )
    stale_after_ms: Mapped[int] = mapped_column(Integer, nullable=False, default=3000)
    # Spike filter (gateway): a tick whose mid moves more than this % from the last
    # accepted mid is held, and the symbol is SUSPECT (untradable), until
    # `spike_confirm_ticks` consecutive real ticks confirm the new level.
    # spike_confirm_ticks = 1 effectively disables the filter.
    max_tick_jump_pct: Mapped[Decimal] = mapped_column(
        RATIO, nullable=False, default=Decimal("1"), server_default=text("1")
    )
    spike_confirm_ticks: Mapped[int] = mapped_column(
        SmallInteger, nullable=False, default=3, server_default=text("3")
    )
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)

    __table_args__ = (
        CheckConstraint("digits BETWEEN 0 AND 8", name="digits_range"),
        CheckConstraint("point > 0 AND tick_size > 0 AND contract_size > 0", name="spec_positive"),
        CheckConstraint(
            "volume_min > 0 AND volume_step > 0 AND volume_max >= volume_min", name="volume_range"
        ),
        CheckConstraint("margin_rate > 0", name="margin_rate_pos"),
        CheckConstraint(
            "spread_markup_points >= 0 AND min_spread_points >= 0 AND stops_level_points >= 0 "
            "AND freeze_level_points >= 0 AND max_deviation_points >= 0",
            name="points_nonneg",
        ),
        CheckConstraint("triple_swap_day BETWEEN 0 AND 7", name="triple_swap_day"),
        CheckConstraint("stale_after_ms > 0", name="stale_pos"),
        CheckConstraint("max_tick_jump_pct > 0", name="spike_jump_pos"),
        CheckConstraint("spike_confirm_ticks BETWEEN 1 AND 20", name="spike_confirm_range"),
    )


class GroupSymbol(Base):
    """Per-group overrides of instrument commercial settings."""

    __tablename__ = "group_symbols"

    group_id: Mapped[int] = mapped_column(
        ForeignKey("account_groups.id", ondelete="CASCADE"), primary_key=True
    )
    instrument_id: Mapped[int] = mapped_column(
        ForeignKey("instruments.id", ondelete="CASCADE"), primary_key=True
    )
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    spread_markup_points: Mapped[int | None] = mapped_column(Integer)
    commission_per_lot: Mapped[Decimal | None] = mapped_column(MONEY)
    swap_long: Mapped[Decimal | None] = mapped_column(POINTS)
    swap_short: Mapped[Decimal | None] = mapped_column(POINTS)
    margin_rate: Mapped[Decimal | None] = mapped_column(RATIO)


class InstrumentSession(Base):
    """Weekly trading windows (UTC). No rows = trade 24x5 (Mon 00:00–Fri 23:59)."""

    __tablename__ = "instrument_sessions"

    id: Mapped[int] = mapped_column(Integer, Identity(), primary_key=True)
    instrument_id: Mapped[int] = mapped_column(
        ForeignKey("instruments.id", ondelete="CASCADE"), nullable=False
    )
    day_of_week: Mapped[int] = mapped_column(SmallInteger, nullable=False)  # ISO 1=Mon..7=Sun
    open_time: Mapped[time] = mapped_column(Time, nullable=False)
    close_time: Mapped[time] = mapped_column(Time, nullable=False)

    __table_args__ = (
        UniqueConstraint("instrument_id", "day_of_week", "open_time"),
        CheckConstraint("day_of_week BETWEEN 1 AND 7", name="dow"),
        CheckConstraint("close_time > open_time", name="window"),
    )
