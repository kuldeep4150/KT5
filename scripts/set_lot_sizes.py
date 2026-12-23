"""Make 1 lot in KT5 equal 1 lot on the exchange for the Indian index and commodity futures.

Run with 'Set lot sizes.cmd' after 'Kite login.cmd'. Safe to run again (lot sizes change now and then).
The exchange lot size is read from Kite. KT5 books profit as: price change x lots x contract size, so
contract size = lot size, except the two gold contracts, which are priced per 10 grams:
    GOLD  (1 kg lot)    -> 1 lot = 100 x the price change
    GOLDM (100 g lot)   -> 1 lot =  10 x the price change
Volume is whole lots (minimum 1, step 1). It refuses to run while any of these symbols has an open
position or a pending order, because the profit of those trades would change.
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
from datetime import date
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import run_local_services as r  # noqa: E402

ROOT = r.ROOT
# KT5 symbol -> (Kite exchange, Kite name, fixed contract size or None = use the Kite lot size)
FUTURES = {
    "NIFTY": ("NFO", "NIFTY", None),
    "BANKNIFTY": ("NFO", "BANKNIFTY", None),
    "SENSEX": ("BFO", "SENSEX", None),
    "GOLD": ("MCX", "GOLD", Decimal(100)),
    "GOLDM": ("MCX", "GOLDM", Decimal(10)),
    "SILVER": ("MCX", "SILVER", Decimal(30)),
    "SILVERM": ("MCX", "SILVERM", Decimal(5)),
    "CRUDEOIL": ("MCX", "CRUDEOIL", Decimal(100)),
    "CRUDEOILM": ("MCX", "CRUDEOILM", Decimal(10)),
    "NATURALGAS": ("MCX", "NATURALGAS", Decimal(1250)),
    "COPPER": ("MCX", "COPPER", Decimal(2500)),
    "ALUMINIUM": ("MCX", "ALUMINIUM", Decimal(5000)),
}


async def apply(plan: dict[str, Decimal]) -> int:
    from sqlalchemy import func, select
    from app.db.session import SessionLocal, engine
    from app.models import Instrument, Order, Position
    from app.models.enums import OrderState, PositionStatus

    try:
        async with SessionLocal() as s, s.begin():
            rows = (await s.scalars(select(Instrument).where(Instrument.symbol.in_(list(plan))))).all()
            ids = [i.id for i in rows]
            open_pos = await s.scalar(select(func.count()).select_from(Position).where(
                Position.instrument_id.in_(ids), Position.status == PositionStatus.OPEN))
            placed = await s.scalar(select(func.count()).select_from(Order).where(
                Order.instrument_id.in_(ids), Order.state == OrderState.PLACED))
            if open_pos or placed:
                print(f"STOPPED: {open_pos} open position(s) and {placed} pending order(s) exist in these symbols.")
                print("Close or cancel them first, then run this again. Nothing was changed.")
                return 1
            for i in rows:
                print(f"  {i.symbol}: contract size {i.contract_size} -> {plan[i.symbol]}")
                i.contract_size = plan[i.symbol]
                i.volume_min = Decimal(1)
                i.volume_step = Decimal(1)
                if i.volume_max < i.volume_min:
                    i.volume_max = Decimal(100)
            missing = set(plan) - {i.symbol for i in rows}
            for m in sorted(missing):
                print(f"  {m}: not in KT5 (skipped)")
    finally:
        await engine.dispose()
    return 0


def main() -> int:
    from kiteconnect import KiteConnect

    kite_env = ROOT / "infra" / "kite.env"
    gw_env = ROOT / "infra" / "gateway.env"
    if not kite_env.is_file() or not gw_env.is_file():
        print("Run 'Kite login.cmd' and 'Start KT5 services.cmd' first.")
        return 2
    saved = json.loads(kite_env.read_text())
    kite = KiteConnect(api_key=saved["KITE_API_KEY"])
    kite.set_access_token(saved["KITE_ACCESS_TOKEN"])
    today = date.today()
    plan: dict[str, Decimal] = {}
    cache: dict[str, list] = {}
    print("Lot sizes from the exchange (through Kite):")
    for sym, (exchange, name, fixed) in FUTURES.items():
        try:
            if exchange not in cache:
                cache[exchange] = kite.instruments(exchange)
        except Exception as e:  # noqa: BLE001
            print(f"Kite said: {e}\nRun 'Kite login.cmd' again, then retry.")
            return 1
        futs = [i for i in cache[exchange]
                if i["name"] == name and i["instrument_type"] == "FUT" and i["expiry"] >= today]
        if not futs:
            print(f"  {sym}: no future found on Kite (skipped)")
            continue
        c = min(futs, key=lambda i: i["expiry"])
        lot = Decimal(str(c["lot_size"]))
        plan[sym] = fixed if fixed is not None else lot
        print(f"  {sym}: {c['tradingsymbol']} lot size {lot}" + (f" (MCX contract size, KT5 uses {fixed})" if fixed else ""))
    if not plan:
        print("Nothing to change.")
        return 1
    print("\nThis changes how profit, loss and margin are worked out for new trades in these symbols.")
    if input("Type YES to go ahead: ").strip() != "YES":
        print("Cancelled. Nothing was changed.")
        return 1
    os.environ.update(r.environment(gw_env))
    sys.path.insert(0, str(ROOT / "backend"))
    print("\nUpdating KT5:")
    code = asyncio.run(apply(plan))
    if code == 0:
        print("\nSUCCESS. Now close and restart 'Start KT5 services.cmd' (or run 'Host website on this server.cmd').")
    return code


if __name__ == "__main__":
    sys.exit(main())
