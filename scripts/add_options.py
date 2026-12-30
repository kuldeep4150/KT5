"""Nifty, Banknifty and Sensex OPTIONS in KT5: nearest expiry, 300 points each side of the live ATM.

Run with 'Options.cmd' after 'Kite login.cmd'. Leave the window open: every 3 minutes it
re-centres the range on the live ATM and adds any new strikes.

  Nifty      step  50 -> 13 strikes x call/put
  Banknifty  step 100 ->  7 strikes x call/put
  Sensex     step 100 ->  7 strikes x call/put

Clients can only BUY these (trade mode LONG_ONLY; closing is always allowed). Strikes that
fall out of the range, and old expiries, become CLOSE_ONLY: nobody can open them, but a
client who holds one can still close it. Margin = the full premium (1:1 leverage tier on every option).
The feed ('Start Kite feed.cmd') picks up the strikes by itself from infra\\kite_options.json.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import sys
import time
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import run_local_services as r  # noqa: E402

ROOT = r.ROOT
HALF_RANGE = 300  # index points each side of the ATM
EVERY_S = 180
# name -> (Kite exchange of the options, spot quote key, strike step)
INDEXES = {
    "NIFTY": ("NFO", "NSE:NIFTY 50", 50),
    "BANKNIFTY": ("NFO", "NSE:NIFTY BANK", 100),
    "SENSEX": ("BFO", "BSE:SENSEX", 100),
}


def wanted_strikes(spot: float, step: int) -> list[int]:
    atm = int(round(spot / step)) * step
    return list(range(atm - HALF_RANGE, atm + HALF_RANGE + 1, step))


def pick(kite, chains: dict, name: str, exchange: str, spot: float, step: int):
    """-> (expiry, [kite instrument rows in range], [all rows of that expiry])"""
    if exchange not in chains:
        chains[exchange] = kite.instruments(exchange)
    today = date.today()
    rows = [i for i in chains[exchange]
            if i["name"] == name and i["instrument_type"] in ("CE", "PE") and i["expiry"] > today + timedelta(days=1)]  # the day before an expiry, move on to the next one
    if not rows:
        return None, [], []
    expiry = min(i["expiry"] for i in rows)
    same = [i for i in rows if i["expiry"] == expiry]
    strikes = set(wanted_strikes(spot, step))
    return expiry, [i for i in same if int(i["strike"]) in strikes], same


async def apply(plan: list[dict], keep_open: set[str], streaming: set[str], margin_rate: Decimal) -> tuple[int, int]:
    from sqlalchemy import select, update

    from app.db.session import SessionLocal, engine
    from app.models import Instrument
    from app.models.enums import AssetClass, MarginCalcMode, OrderState, SwapMode, SymbolTradeMode

    added = 0
    try:
        async with SessionLocal() as s, s.begin():
            have = set((await s.scalars(select(Instrument.source_symbol))).all())
            n_order = int((await s.scalar(select(Instrument.sort_order).order_by(Instrument.sort_order.desc())
                                          .limit(1))) or 0)
            for x in plan:
                if x["source"] in have:
                    continue
                n_order += 1
                s.add(Instrument(
                    symbol=x["source"][:32], source_symbol=x["source"], description=x["name"][:128],
                    asset_class=AssetClass.OPTION, base_currency="INR", profit_currency="INR",
                    margin_currency="INR", digits=2, point=Decimal("0.01"), tick_size=x["tick"],
                    contract_size=x["lot"], volume_min=Decimal("1"), volume_max=Decimal("1000"),
                    volume_step=Decimal("1"), margin_calc_mode=MarginCalcMode.CFD, margin_rate=Decimal(1),
                    swap_mode=SwapMode.DISABLED, triple_swap_day=0, trade_mode=SymbolTradeMode.LONG_ONLY,
                    stale_after_ms=10000, max_tick_jump_pct=Decimal("60"), sort_order=5000 + n_order,
                    is_active=True))
                added += 1
            await s.flush()
            await s.execute(update(Instrument).where(Instrument.asset_class == AssetClass.OPTION)
                            .values(margin_rate=Decimal(1)))  # (fixes strikes made by the first version)
            # leverage 1:1 on every option, so the margin of a bought option is its full premium
            from app.models import AccountGroup, LeverageTier
            gids = (await s.scalars(select(AccountGroup.id))).all()
            oids = (await s.scalars(select(Instrument.id).where(Instrument.asset_class == AssetClass.OPTION))).all()
            have_t = set((await s.execute(select(LeverageTier.group_id, LeverageTier.instrument_id)
                                          .where(LeverageTier.notional_from_usd == 0))).all())
            for g in gids:
                for i in oids:
                    if (g, i) not in have_t:
                        s.add(LeverageTier(group_id=g, instrument_id=i, notional_from_usd=Decimal(0), max_leverage=1))
            # expired strikes disappear from the platform (unless a client still holds one or has an order on it)
            from app.models import Order, Position
            busy = set((await s.scalars(select(Position.instrument_id))).all())
            busy |= set((await s.scalars(select(Order.instrument_id).where(Order.state == OrderState.PLACED))).all())
            old = (await s.scalars(select(Instrument).where(
                Instrument.asset_class == AssetClass.OPTION, Instrument.is_active.is_(True),
                Instrument.source_symbol.not_in(streaming)))).all()
            for inst in old:
                if inst.id not in busy:
                    inst.is_active = False
            # in range -> buy only; everything else that is an option -> close only
            await s.execute(update(Instrument).where(Instrument.asset_class == AssetClass.OPTION)
                            .values(trade_mode=SymbolTradeMode.CLOSE_ONLY))
            if keep_open:
                await s.execute(update(Instrument).where(Instrument.source_symbol.in_(keep_open))
                                .values(trade_mode=SymbolTradeMode.LONG_ONLY, is_active=True))
    finally:
        await engine.dispose()
    return added, len(keep_open)


async def top_leverage() -> Decimal:
    from sqlalchemy import func, select

    from app.db.session import SessionLocal, engine
    from app.models import AccountGroup

    try:
        async with SessionLocal() as s:
            v = await s.scalar(select(func.max(AccountGroup.max_leverage)))
    finally:
        await engine.dispose()
    return Decimal(int(v or 100))


def cycle(kite, chains: dict, ever: dict, margin_rate: Decimal) -> None:
    spots = kite.ltp([k for _, k, _ in INDEXES.values()])
    plan: list[dict] = []
    keep_open: set[str] = set()
    for name, (exchange, key, step) in INDEXES.items():
        spot = (spots.get(key) or {}).get("last_price")
        if not spot:
            print(f"  {name}: no live price yet, skipped")
            continue
        expiry, rows, _same = pick(kite, chains, name, exchange, spot, step)
        if expiry is None:
            print(f"  {name}: no option contracts found")
            continue
        for i in rows:
            sym = i["tradingsymbol"]
            keep_open.add(sym)
            ever[sym] = {"t": int(i["instrument_token"]), "e": i["expiry"].isoformat()}
            plan.append({"source": sym, "lot": Decimal(str(i["lot_size"])), "tick": Decimal(str(i["tick_size"])),
                         "name": f"{name} {expiry:%d %b %Y} {int(i['strike'])} {i['instrument_type']}"})
        atm = int(round(spot / step)) * step
        print(f"  {name}: spot {spot:.2f}  ATM {atm}  expiry {expiry:%d %b}  {len(rows)} contracts")
    for sym in [k for k, v in ever.items() if v["e"] < date.today().isoformat()]:
        del ever[sym]  # expired: stop streaming
    if not plan:
        return
    added, live = asyncio.run(apply(plan, keep_open, set(ever), margin_rate))
    # the feed streams every strike added today (so old strikes that clients hold keep their prices)
    (ROOT / "infra" / "kite_options.json").write_text(json.dumps(ever))
    print(f"  {added} new strikes added; {live} open for buying; {len(ever)} streaming.")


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
    os.environ.update(r.environment(gw_env))
    sys.path.insert(0, str(ROOT / "backend"))
    margin_rate = asyncio.run(top_leverage())  # so the margin of a bought option is its full premium
    print(f"Options: 300 points each side of the ATM, nearest expiry, buy only.")
    chains: dict = {}
    ever: dict = {}
    try:  # strikes already streaming earlier today keep streaming after a restart
        f = ROOT / "infra" / "kite_options.json"
        if f.is_file() and time.strftime("%Y-%m-%d", time.localtime(f.stat().st_mtime)) == date.today().isoformat():
            ever = {k: (v if isinstance(v, dict) else {"t": v, "e": date.today().isoformat()})
                    for k, v in json.loads(f.read_text()).items()}
    except (OSError, ValueError):
        ever = {}
    day = date.today()
    while True:
        if date.today() != day:  # new day: reload the contract lists
            day, chains = date.today(), {}  # strikes still held keep streaming until they expire
        print(time.strftime("%H:%M:%S"))
        try:
            cycle(kite, chains, ever, margin_rate)
        except Exception as e:  # noqa: BLE001
            msg = re.sub(r"\s+", " ", str(e))[:300]
            print(f"  problem: {msg}")
            if "token" in msg.lower() or "login" in msg.lower():
                print("  Run 'Kite login.cmd' again, then start this again.")
                return 1
        time.sleep(EVERY_S)


if __name__ == "__main__":
    sys.exit(main())
