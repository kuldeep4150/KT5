from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Identity,
    Index,
    Integer,
    String,
    func,
)
from sqlalchemy.dialects.postgresql import CIDR, JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import PRICE, Base, CreatedAtMixin, enum_col
from app.models.enums import BridgeEventType, BridgeStatus, Timeframe


class BridgeSource(CreatedAtMixin, Base):
    """An authorised price feed (one MT5 terminal running KT5_PRICE_BRIDGE.mq5)."""

    __tablename__ = "bridge_sources"

    id: Mapped[int] = mapped_column(Integer, Identity(), primary_key=True)
    name: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    api_key_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    allowed_cidr: Mapped[str | None] = mapped_column(CIDR)
    status: Mapped[BridgeStatus] = mapped_column(
        enum_col(BridgeStatus), nullable=False, default=BridgeStatus.DISCONNECTED
    )
    connected_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_tick_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_sequence: Mapped[int | None] = mapped_column(BigInteger)
    terminal_info: Mapped[dict[str, Any] | None] = mapped_column(JSONB)


class BridgeEvent(Base):
    __tablename__ = "bridge_events"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    source_id: Mapped[int] = mapped_column(
        ForeignKey("bridge_sources.id", ondelete="CASCADE"), nullable=False
    )
    event_type: Mapped[BridgeEventType] = mapped_column(enum_col(BridgeEventType), nullable=False)
    instrument_id: Mapped[int | None] = mapped_column(ForeignKey("instruments.id"))
    details: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    __table_args__ = (Index("ix_bridge_events_source_created", "source_id", "created_at"),)


class Tick(Base):
    """Raw validated ticks (pre-markup) for audit, dispute resolution and bar
    rebuilds. Old rows are deleted by app.maintenance. At high volume partition
    monthly by received_at, or move to
    a TimescaleDB hypertable; see docs/architecture.md.
    """

    __tablename__ = "ticks"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    instrument_id: Mapped[int] = mapped_column(ForeignKey("instruments.id"), nullable=False)
    source_id: Mapped[int] = mapped_column(ForeignKey("bridge_sources.id"), nullable=False)
    sequence: Mapped[int] = mapped_column(BigInteger, nullable=False)
    bid: Mapped[Decimal] = mapped_column(PRICE, nullable=False)
    ask: Mapped[Decimal] = mapped_column(PRICE, nullable=False)
    source_ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    __table_args__ = (
        CheckConstraint("bid > 0 AND ask >= bid", name="bid_ask"),
        Index("ix_ticks_instrument_source_ts", "instrument_id", "source_ts"),
    )


class Bar(Base):
    """OHLC bars built from BID prices (MT5 convention). M1 is the base
    series; higher timeframes are materialised by the bar aggregator."""

    __tablename__ = "bars"

    instrument_id: Mapped[int] = mapped_column(
        ForeignKey("instruments.id", ondelete="CASCADE"), primary_key=True
    )
    timeframe: Mapped[Timeframe] = mapped_column(enum_col(Timeframe), primary_key=True)
    open_time: Mapped[datetime] = mapped_column(DateTime(timezone=True), primary_key=True)
    open: Mapped[Decimal] = mapped_column(PRICE, nullable=False)
    high: Mapped[Decimal] = mapped_column(PRICE, nullable=False)
    low: Mapped[Decimal] = mapped_column(PRICE, nullable=False)
    close: Mapped[Decimal] = mapped_column(PRICE, nullable=False)
    tick_volume: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    spread_points: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    __table_args__ = (
        CheckConstraint("high >= low AND high >= open AND high >= close AND low <= open AND low <= close",
                        name="ohlc"),
    )
