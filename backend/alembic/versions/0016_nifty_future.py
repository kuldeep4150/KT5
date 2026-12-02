"""NIFTY current-month future (display-only, fed from Zerodha Kite)

Revision ID: 0016
Revises: 0015
Create Date: 2026-12-02

Adds one instrument, NIFTY. Its feed symbol is the fixed alias "NIFTY-I" (the
current-month contract), so rolling to the next expiry never needs a migration:
scripts/kite_feed.py picks the live contract itself.

Trading is DISABLED: the price shows in Market Watch and on charts, nobody can
open a position. To allow trading later, change Trade mode to FULL in the super
admin panel (it also needs an INR/USD rate before margin and P&L can be computed).
"""
from collections.abc import Sequence
from decimal import Decimal

import sqlalchemy as sa
from alembic import op

revision: str = "0016"
down_revision: str | None = "0015"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

D = Decimal

NIFTY = dict(
    symbol="NIFTY", source_symbol="NIFTY-I", description="Nifty 50 Index Future (current month, INR)",
    asset_class="INDEX", base_currency="INR", profit_currency="INR", margin_currency="INR",
    digits=2, point=D("0.01"), tick_size=D("0.05"), contract_size=D("1"),
    volume_min=D("1"), volume_max=D("10000"), volume_step=D("1"),
    margin_calc_mode="CFD", margin_rate=D("1"),
    spread_markup_points=0, min_spread_points=0, stops_level_points=0,
    freeze_level_points=0, max_deviation_points=50,
    swap_mode="DISABLED", swap_long=D("0"), swap_short=D("0"), triple_swap_day=0,
    trade_mode="DISABLED", stale_after_ms=5000, sort_order=90, is_active=True,
)


def _table() -> sa.TableClause:
    def _type(v: object) -> sa.types.TypeEngine:
        if isinstance(v, bool):
            return sa.Boolean()
        if isinstance(v, int):
            return sa.Integer()
        if isinstance(v, Decimal):
            return sa.Numeric(18, 8)
        return sa.String()

    return sa.table("instruments", *(sa.column(k, _type(v)) for k, v in NIFTY.items()))


def upgrade() -> None:
    op.bulk_insert(_table(), [NIFTY])


def downgrade() -> None:
    op.execute("DELETE FROM instruments WHERE symbol = 'NIFTY'")
