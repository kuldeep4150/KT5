"""Adds KT5's extra symbols (crypto, silver, forex crosses) to a database.

    python scripts/add_symbols.py            hosted database (infra/owner.env, restricted role)
    python scripts/add_symbols.py --local    whatever KT5_DATABASE_URL says

A symbol that already exists is left exactly as it is. Crypto values were copied from the broker's
MT5 specification on 2026-11-29 and silver's on 2026-11-30; margin_rate 2 gives 2% margin at 1:100
account leverage (less at higher leverage), margin_rate 1 gives 1%. The forex crosses use the same
terms as the forex majors; the gateway logs any difference from the feed's specification.
"""

from __future__ import annotations

import asyncio
import os
import sys
from decimal import Decimal

from setup_database import ROOT

sys.path.insert(0, str(ROOT / "backend"))
D = Decimal


def _crypto(symbol: str, base: str, digits: int, contract: str, deviation: int, order: int, text: str) -> dict:
    point = D(1).scaleb(-digits)
    return dict(
        symbol=symbol, source_symbol=symbol, description=text, asset_class="CRYPTO",
        base_currency=base, profit_currency="USD", margin_currency="USD",
        digits=digits, point=point, tick_size=point, contract_size=D(contract),
        volume_min=D("0.01"), volume_max=D("100"), volume_step=D("0.01"),
        margin_calc_mode="CFD", margin_rate=D("2"),
        spread_markup_points=0, min_spread_points=0, stops_level_points=10, freeze_level_points=0,
        max_deviation_points=deviation, swap_mode="POINTS", swap_long=D("0"), swap_short=D("0"),
        triple_swap_day=3, trade_mode="FULL", stale_after_ms=3000, max_tick_jump_pct=D("3"),
        spike_confirm_ticks=3, sort_order=order, is_active=True,
    )


def _cross(symbol: str, order: int, text: str) -> dict:
    """A forex pair without the US dollar: margin in its first currency, profit in its second."""
    point = D("0.00001")
    return dict(
        symbol=symbol, source_symbol=symbol, description=text, asset_class="FOREX",
        base_currency=symbol[:3], profit_currency=symbol[3:], margin_currency=symbol[:3],
        digits=5, point=point, tick_size=point, contract_size=D("100000"),
        volume_min=D("0.01"), volume_max=D("100"), volume_step=D("0.01"),
        margin_calc_mode="FOREX", margin_rate=D("1"),
        spread_markup_points=0, min_spread_points=0, stops_level_points=0, freeze_level_points=0,
        max_deviation_points=50, swap_mode="POINTS", swap_long=D("0"), swap_short=D("0"),
        triple_swap_day=3, trade_mode="FULL", stale_after_ms=3000, max_tick_jump_pct=D("1"),
        spike_confirm_ticks=3, sort_order=order, is_active=True,
    )


SILVER = dict(
    symbol="XAGUSD", source_symbol="XAGUSD", description="Silver vs US Dollar", asset_class="METAL",
    base_currency="XAG", profit_currency="USD", margin_currency="USD",
    digits=3, point=D("0.001"), tick_size=D("0.001"), contract_size=D("1000"),
    volume_min=D("0.01"), volume_max=D("100"), volume_step=D("0.01"),
    margin_calc_mode="CFD", margin_rate=D("1"),
    spread_markup_points=0, min_spread_points=0, stops_level_points=30, freeze_level_points=0,
    max_deviation_points=50, swap_mode="POINTS", swap_long=D("0"), swap_short=D("0"),
    triple_swap_day=3, trade_mode="FULL", stale_after_ms=3000, max_tick_jump_pct=D("3"),
    spike_confirm_ticks=3, sort_order=81, is_active=True,
)

SYMBOLS = (
    SILVER,
    _cross("EURGBP", 72, "Euro vs Great Britain Pound"),
    _cross("EURCHF", 73, "Euro vs Swiss Franc"),
    _cross("GBPCHF", 74, "Great Britain Pound vs Swiss Franc"),
    _cross("AUDCHF", 75, "Australian Dollar vs Swiss Franc"),
    _cross("CADCHF", 76, "Canadian Dollar vs Swiss Franc"),
    _cross("NZDCHF", 77, "New Zealand Dollar vs Swiss Franc"),
    _crypto("BTCUST", "BTC", 2, "1", 5000, 90, "Bitcoin vs Tether USD CFD"),
    _crypto("XRPUSD", "XRP", 4, "10000", 50, 100, "Ripple vs US Dollar"),
)


async def add() -> None:
    from sqlalchemy import or_, select

    from app.db.session import SessionLocal, engine
    from app.models import Instrument
    from app.models.enums import ActorType, AssetClass, MarginCalcMode, SwapMode, SymbolTradeMode
    from app.services.audit import audit

    enums = {"asset_class": AssetClass, "margin_calc_mode": MarginCalcMode, "swap_mode": SwapMode,
             "trade_mode": SymbolTradeMode}
    try:
        async with SessionLocal() as s, s.begin():
            for values in SYMBOLS:
                name = values["symbol"]
                if await s.scalar(select(Instrument.id).where(
                        or_(Instrument.symbol == name, Instrument.source_symbol == name))):
                    print(f"{name}: already exists, not changed")
                    continue
                row = Instrument(**{k: enums[k](v) if k in enums else v for k, v in values.items()})
                s.add(row)
                await s.flush()
                audit(s, actor_type=ActorType.SYSTEM, actor_user_id=None, action="instrument.create",
                      entity_type="instrument", entity_id=str(row.id), before=None,
                      after={**{k: str(v) for k, v in values.items()}, "via": "scripts/add_symbols.py"})
                print(f"{name}: added")
    finally:
        await engine.dispose()


def main(argv: list[str]) -> int:
    if "--local" not in argv:
        from render_database_url import build

        os.environ["KT5_DATABASE_URL"] = build()
        os.environ["KT5_ENV"] = "dev"  # only the database is used
    asyncio.run(add())
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
