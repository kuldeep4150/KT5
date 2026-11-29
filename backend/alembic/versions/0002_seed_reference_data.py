"""seed reference data: account groups, house ledger accounts, instruments

Revision ID: 0002
Revises: 0001
Create Date: 2026-11-28
"""
from collections.abc import Sequence
from decimal import Decimal

import sqlalchemy as sa

from alembic import op

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

D = Decimal

GROUPS = [
    dict(name="STANDARD-USD", account_type="STANDARD", currency="USD", default_leverage=100,
         max_leverage=500, margin_call_level=D("100"), stop_out_level=D("50"),
         commission_per_lot=D("0"), negative_balance_protection=True, is_active=True),
    dict(name="CENT-USC", account_type="CENT", currency="USC", default_leverage=100,
         max_leverage=500, margin_call_level=D("100"), stop_out_level=D("50"),
         commission_per_lot=D("0"), negative_balance_protection=True, is_active=True),
]

# purpose -> (kind, label)
HOUSE_LEDGERS = {
    "HOUSE_CASH": ("ASSET", "Client money received"),
    "HOUSE_CREDIT_FACILITY": ("EXPENSE", "Credit / bonus granted"),
    "HOUSE_TRADING_PNL": ("INCOME", "B-book trading P&L"),
    "HOUSE_COMMISSION": ("INCOME", "Commission income"),
    "HOUSE_SWAP": ("INCOME", "Swap income"),
    "HOUSE_NEGATIVE_BALANCE": ("EXPENSE", "Negative balance write-offs"),
    "HOUSE_ADJUSTMENT": ("EQUITY", "Manual adjustments"),
    "FX_CONVERSION": ("EQUITY", "USD/USC conversion clearing"),
}


def _fx(symbol, base, quote, digits, desc, order):
    point = D(1).scaleb(-digits)
    return dict(
        symbol=symbol, source_symbol=symbol, description=desc, asset_class="FOREX",
        base_currency=base, profit_currency=quote, margin_currency=base,
        digits=digits, point=point, tick_size=point, contract_size=D("100000"),
        volume_min=D("0.01"), volume_max=D("100"), volume_step=D("0.01"),
        margin_calc_mode="FOREX", margin_rate=D("1"),
        spread_markup_points=0, min_spread_points=0, stops_level_points=0,
        freeze_level_points=0, max_deviation_points=50,
        swap_mode="POINTS", swap_long=D("0"), swap_short=D("0"), triple_swap_day=3,
        trade_mode="FULL", stale_after_ms=3000, sort_order=order, is_active=True,
    )


INSTRUMENTS = [
    _fx("EURUSD", "EUR", "USD", 5, "Euro vs US Dollar", 10),
    _fx("GBPUSD", "GBP", "USD", 5, "Great Britain Pound vs US Dollar", 20),
    _fx("USDJPY", "USD", "JPY", 3, "US Dollar vs Japanese Yen", 30),
    _fx("USDCHF", "USD", "CHF", 5, "US Dollar vs Swiss Franc", 40),
    _fx("USDCAD", "USD", "CAD", 5, "US Dollar vs Canadian Dollar", 50),
    _fx("AUDUSD", "AUD", "USD", 5, "Australian Dollar vs US Dollar", 60),
    _fx("NZDUSD", "NZD", "USD", 5, "New Zealand Dollar vs US Dollar", 70),
    {
        **_fx("XAUUSD", "XAU", "USD", 2, "Gold vs US Dollar", 80),
        "asset_class": "METAL",
        "contract_size": D("100"),  # 1 lot = 100 oz
        "margin_currency": "USD",
        "margin_calc_mode": "CFD",  # margin = lots * 100 * price / leverage
        "volume_max": D("50"),
    },
]


def _typed_table(name: str, sample: dict) -> sa.TableClause:
    """Lightweight table with column types inferred from a sample row
    (needed for offline `--sql` literal rendering; avoids importing models)."""

    def _type(v: object) -> sa.types.TypeEngine:
        if isinstance(v, bool):
            return sa.Boolean()
        if isinstance(v, int):
            return sa.Integer()
        if isinstance(v, Decimal):
            return sa.Numeric(18, 8)
        return sa.String()

    return sa.table(name, *(sa.column(k, _type(v)) for k, v in sample.items()))


def upgrade() -> None:
    op.bulk_insert(_typed_table("account_groups", GROUPS[0]), GROUPS)

    ledgers = _typed_table(
        "ledger_accounts", dict(code="", name="", kind="", purpose="", currency="")
    )
    op.bulk_insert(
        ledgers,
        [
            dict(code=f"HOUSE:{ccy}:{purpose.removeprefix('HOUSE_')}", name=f"{label} ({ccy})", kind=kind,
                 purpose=purpose, currency=ccy)
            for ccy in ("USD", "USC")
            for purpose, (kind, label) in HOUSE_LEDGERS.items()
        ],
    )

    op.bulk_insert(_typed_table("instruments", INSTRUMENTS[0]), INSTRUMENTS)


def downgrade() -> None:
    symbols = ", ".join(f"'{i['symbol']}'" for i in INSTRUMENTS)
    op.execute(f"DELETE FROM instruments WHERE symbol IN ({symbols})")
    op.execute("DELETE FROM ledger_accounts WHERE trading_account_login IS NULL AND code LIKE 'HOUSE:%'")
    names = ", ".join(f"'{g['name']}'" for g in GROUPS)
    op.execute(f"DELETE FROM account_groups WHERE name IN ({names})")
