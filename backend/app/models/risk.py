from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Identity,
    Index,
    Integer,
    String,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import INET, JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import LEVEL, MONEY, VOLUME, Base, TimestampMixin, enum_col
from app.models.enums import ActorType, RiskEventType


class RiskEvent(Base):
    """Append-only record of margin calls, stop-outs and liquidations, with the
    account state snapshot that justified the action."""

    __tablename__ = "risk_events"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    account_login: Mapped[int] = mapped_column(
        ForeignKey("trading_accounts.login", ondelete="RESTRICT"), nullable=False
    )
    event_type: Mapped[RiskEventType] = mapped_column(enum_col(RiskEventType), nullable=False)
    position_ticket: Mapped[int | None] = mapped_column(ForeignKey("positions.ticket"))
    balance: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    credit: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    equity: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    margin: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    margin_level: Mapped[Decimal | None] = mapped_column(LEVEL)  # NULL when margin = 0
    details: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    __table_args__ = (Index("ix_risk_events_account_created", "account_login", "created_at"),)


class ExposureLimit(TimestampMixin, Base):
    """Volume caps. NULL scope columns mean 'all'. Most specific row wins."""

    __tablename__ = "exposure_limits"

    id: Mapped[int] = mapped_column(Integer, Identity(), primary_key=True)
    group_id: Mapped[int | None] = mapped_column(ForeignKey("account_groups.id", ondelete="CASCADE"))
    instrument_id: Mapped[int | None] = mapped_column(ForeignKey("instruments.id", ondelete="CASCADE"))
    max_position_lots: Mapped[Decimal | None] = mapped_column(VOLUME)  # per single ticket
    max_account_gross_lots: Mapped[Decimal | None] = mapped_column(VOLUME)  # per account+symbol
    max_open_positions: Mapped[int | None] = mapped_column(Integer)  # per account
    max_house_net_lots: Mapped[Decimal | None] = mapped_column(VOLUME)  # B-book net exposure
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)

    __table_args__ = (
        # one row per scope; NULL ('all') must count as a value, or two
        # global rows could coexist and "most specific wins" is ambiguous
        UniqueConstraint("group_id", "instrument_id", postgresql_nulls_not_distinct=True),
        CheckConstraint(
            "COALESCE(max_position_lots, 1) > 0 AND COALESCE(max_account_gross_lots, 1) > 0 "
            "AND COALESCE(max_open_positions, 1) > 0 AND COALESCE(max_house_net_lots, 1) > 0",
            name="positive_limits",
        ),
    )


class AuditLog(Base):
    """Append-only audit trail for admin and security-relevant actions."""

    __tablename__ = "audit_log"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    actor_type: Mapped[ActorType] = mapped_column(enum_col(ActorType), nullable=False)
    actor_user_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id"))
    action: Mapped[str] = mapped_column(String(64), nullable=False)
    entity_type: Mapped[str] = mapped_column(String(48), nullable=False)
    entity_id: Mapped[str | None] = mapped_column(String(64))
    before: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    after: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    ip_address: Mapped[str | None] = mapped_column(INET)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    __table_args__ = (
        Index("ix_audit_log_entity", "entity_type", "entity_id"),
        Index("ix_audit_log_actor_created", "actor_user_id", "created_at"),
    )
