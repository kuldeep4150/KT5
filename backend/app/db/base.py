"""Declarative base, naming conventions and shared column types.

Financial columns are ALWAYS NUMERIC (mapped to python Decimal). Never Float.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from enum import StrEnum

from sqlalchemy import DateTime, Enum, MetaData, Numeric, func
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

NAMING_CONVENTION = {
    "ix": "ix_%(table_name)s_%(column_0_N_name)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}

# ---- canonical numeric types --------------------------------------------
PRICE = Numeric(18, 8, asdecimal=True)  # quotes, open/close prices, rates
MONEY = Numeric(18, 2, asdecimal=True)  # balances, P&L, commission, swap
VOLUME = Numeric(14, 4, asdecimal=True)  # lots (step 0.01, headroom to 0.0001)
RATIO = Numeric(10, 4, asdecimal=True)  # configured thresholds %, margin rates
# observed margin level %: equity/margin*100 is unbounded as margin -> 0
# (e.g. 100k equity on 5 margin = 2,000,000%), so it needs far more headroom.
LEVEL = Numeric(20, 4, asdecimal=True)
POINTS = Numeric(12, 2, asdecimal=True)  # swaps in points, slippage in points

ZERO = Decimal("0")


def enum_col(enum_cls: type[StrEnum], name: str | None = None) -> Enum:
    """VARCHAR + CHECK enum. Values (not names) are stored."""
    return Enum(
        enum_cls,
        name=name or enum_cls.__name__.lower(),
        native_enum=False,
        create_constraint=True,
        length=32,
        validate_strings=True,
        values_callable=lambda e: [m.value for m in e],
    )


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)


class CreatedAtMixin:
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class TimestampMixin(CreatedAtMixin):
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )
