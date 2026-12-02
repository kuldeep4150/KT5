"""BANKNIFTY (NFO) and GOLD / GOLDM (MCX) current-month futures, display-only

Revision ID: 0018
Revises: 0017
Create Date: 2026-12-02

Adds BANKNIFTY, GOLD and GOLDM. Their feed symbols are fixed aliases
(BANKNIFTY-I, GOLD-I, GOLDM-I) meaning "the current contract"; scripts/kite_feed.py
picks the live contract itself, so rolling to the next expiry needs no migration.

Trading is DISABLED (prices only), like NIFTY. Prices are in INR.
"""
from collections.abc import Sequence
from decimal import Decimal

import sqlalchemy as sa
from alembic import op

revision: str = "0018"
down_revision: str | None = "0017"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

D = Decimal


def _inst(symbol, source, description, asset_class, tick, order):
    return dict(
        symbol=symbol, source_symbol=source, description=description,
        asset_class=asset_class, base_currency="INR", profit_currency="INR", margin_currency="INR",
        digits=2, point=D("0.01"), tick_size=D(tick), contract_size=D("1"),
        volume_min=D("1"), volume_max=D("10000"), volume_step=D("1"),
        margin_calc_mode="CFD", margin_rate=D("1"),
        spread_markup_points=0, min_spread_points=0, stops_level_points=0,
        freeze_level_points=0, max_deviation_points=50,
        swap_mode="DISABLED", swap_long=D("0"), swap_short=D("0"), triple_swap_day=0,
        trade_mode="DISABLED", stale_after_ms=5000, sort_order=order, is_active=True,
    )


NEW = [
    _inst("BANKNIFTY", "BANKNIFTY-I", "Bank Nifty Index Future (current month, INR)", "INDEX", "0.05", 91),
    _inst("GOLD", "GOLD-I", "MCX Gold Future 1 kg (current contract, INR per 10 g)", "METAL", "1", 92),
    _inst("GOLDM", "GOLDM-I", "MCX Gold Mini Future 100 g (current contract, INR per 10 g)", "METAL", "1", 93),
]


def _table() -> sa.TableClause:
    def _type(v: object) -> sa.types.TypeEngine:
        if isinstance(v, bool):
            return sa.Boolean()
        if isinstance(v, int):
            return sa.Integer()
        if isinstance(v, Decimal):
            return sa.Numeric(18, 8)
        return sa.String()

    return sa.table("instruments", *(sa.column(k, _type(v)) for k, v in NEW[0].items()))


def upgrade() -> None:
    op.bulk_insert(_table(), NEW)


def downgrade() -> None:
    op.execute("DELETE FROM instruments WHERE symbol IN ('BANKNIFTY', 'GOLD', 'GOLDM')")
