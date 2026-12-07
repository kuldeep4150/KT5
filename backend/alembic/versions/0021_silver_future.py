"""MCX SILVER current-contract future, display-only

Revision ID: 0021
Revises: 0020
Create Date: 2026-12-07

Adds SILVER (feed symbol SILVER-I = "the current contract"; scripts/kite_feed.py picks the live one).
Trading is DISABLED (prices only). Prices are in INR per kg.
"""
from collections.abc import Sequence
from decimal import Decimal

import sqlalchemy as sa
from alembic import op

revision: str = "0021"
down_revision: str | None = "0020"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

D = Decimal
ROW = dict(
    symbol="SILVER", source_symbol="SILVER-I",
    description="MCX Silver Future 30 kg (current contract, INR per kg)", asset_class="METAL",
    base_currency="INR", profit_currency="INR", margin_currency="INR",
    digits=2, point=D("0.01"), tick_size=D("1"), contract_size=D("1"),
    volume_min=D("1"), volume_max=D("10000"), volume_step=D("1"),
    margin_calc_mode="CFD", margin_rate=D("1"),
    spread_markup_points=0, min_spread_points=0, stops_level_points=0,
    freeze_level_points=0, max_deviation_points=50,
    swap_mode="DISABLED", swap_long=D("0"), swap_short=D("0"), triple_swap_day=0,
    trade_mode="DISABLED", stale_after_ms=5000, sort_order=94, is_active=True,
)


def upgrade() -> None:
    def _type(v: object) -> sa.types.TypeEngine:
        if isinstance(v, bool):
            return sa.Boolean()
        if isinstance(v, int):
            return sa.Integer()
        if isinstance(v, Decimal):
            return sa.Numeric(18, 8)
        return sa.String()

    t = sa.table("instruments", *(sa.column(k, _type(v)) for k, v in ROW.items()))
    op.bulk_insert(t, [ROW])


def downgrade() -> None:
    op.execute("DELETE FROM instruments WHERE symbol = 'SILVER'")
