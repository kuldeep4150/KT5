"""Schema rules that can be checked without a database."""

from sqlalchemy import Float, Index, Numeric, UniqueConstraint

from app.models import Base

# Every column that carries a price, money amount or volume must be NUMERIC.
REQUIRED_NUMERIC = {
    "trading_accounts": ["balance", "credit"],
    "account_groups": ["margin_call_level", "stop_out_level", "commission_per_lot"],
    "instruments": ["point", "tick_size", "contract_size", "volume_min", "volume_max",
                    "volume_step", "margin_rate", "swap_long", "swap_short"],
    "orders": ["volume_initial", "volume_current", "price_trigger", "price_requested",
               "price_fill", "sl", "tp"],
    "positions": ["volume_initial", "volume", "price_open", "sl", "tp", "margin", "commission",
                  "swap", "realized_profit", "price_close"],
    "deals": ["volume", "price", "price_requested", "slippage_points", "quote_bid", "quote_ask",
              "profit", "commission", "swap", "conversion_rate"],
    "journal_lines": ["debit", "credit"],
    "ticks": ["bid", "ask"],
    "bars": ["open", "high", "low", "close"],
    "risk_events": ["balance", "credit", "equity", "margin", "margin_level"],
}


def test_no_float_columns_anywhere():
    for table in Base.metadata.sorted_tables:
        for col in table.columns:
            assert not isinstance(col.type, Float), f"{table.name}.{col.name} is Float"


def test_financial_columns_are_numeric():
    for table_name, cols in REQUIRED_NUMERIC.items():
        table = Base.metadata.tables[table_name]
        for name in cols:
            col_type = table.c[name].type
            assert isinstance(col_type, Numeric) and col_type.asdecimal, f"{table_name}.{name}"


def test_hedging_no_unique_account_instrument_on_positions():
    positions = Base.metadata.tables["positions"]
    forbidden = {"account_login", "instrument_id"}
    for c in positions.constraints:
        if isinstance(c, UniqueConstraint):
            assert {col.name for col in c.columns} != forbidden
    for ix in positions.indexes:
        assert isinstance(ix, Index)
        if ix.unique:
            assert {col.name for col in ix.columns} != forbidden


def test_close_orders_target_a_position_ticket():
    orders = Base.metadata.tables["orders"]
    assert "position_ticket" in orders.c
    names = {c.name for c in orders.constraints if c.name}
    assert "ck_orders_close_targets_position" in names


def test_ticket_sequences_are_disjoint_ranges():
    starts = {
        t: Base.metadata.tables[t].c.ticket.identity.start
        for t in ("orders", "deals", "positions")
    }
    assert len(set(starts.values())) == 3


def test_margin_level_column_fits_tiny_margin():
    # 100k equity on 5.00 margin = 2,000,000% must not overflow
    col = Base.metadata.tables["risk_events"].c.margin_level.type
    assert col.precision - col.scale >= 10


def test_scope_uniques_treat_null_as_value():
    for table, cols in (("leverage_tiers", {"group_id", "instrument_id", "notional_from_usd"}),
                        ("exposure_limits", {"group_id", "instrument_id"})):
        ucs = [c for c in Base.metadata.tables[table].constraints
               if isinstance(c, UniqueConstraint) and {x.name for x in c.columns} == cols]
        assert ucs and ucs[0].dialect_options["postgresql"]["nulls_not_distinct"], table
