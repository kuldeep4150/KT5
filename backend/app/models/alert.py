"""Price alerts: "tell me when this symbol reaches that price". Nothing is traded."""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import BigInteger, CheckConstraint, DateTime, ForeignKey, Identity, Index, String, func, text
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import PRICE, Base, enum_col
from app.models.enums import AlertDirection, AlertStatus


class PriceAlert(Base):
    __tablename__ = "price_alerts"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    instrument_id: Mapped[int] = mapped_column(ForeignKey("instruments.id", ondelete="CASCADE"), nullable=False)
    # whose prices are watched: the bid including this group's markup, as the client sees it
    group_id: Mapped[int] = mapped_column(ForeignKey("account_groups.id", ondelete="CASCADE"), nullable=False)
    direction: Mapped[AlertDirection] = mapped_column(enum_col(AlertDirection), nullable=False)
    price: Mapped[Decimal] = mapped_column(PRICE, nullable=False)
    note: Mapped[str | None] = mapped_column(String(120))
    status: Mapped[AlertStatus] = mapped_column(enum_col(AlertStatus), nullable=False, default=AlertStatus.ACTIVE)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    triggered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    triggered_price: Mapped[Decimal | None] = mapped_column(PRICE)

    __table_args__ = (
        CheckConstraint("price > 0", name="positive_price"),
        Index("ix_price_alerts_user_created", "user_id", "created_at"),
        Index("ix_price_alerts_active", "instrument_id", postgresql_where=text("status = 'ACTIVE'")),
    )
