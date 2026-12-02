"""Add the Nifty 100 shares to KT5 (display-only, trading off).

Run with 'Add Nifty100.cmd' after 'Kite login.cmd'. Safe to run again: shares already
added are skipped. Restart 'Start KT5 services' and 'Start Kite feed' afterwards.
"""
from __future__ import annotations

import asyncio
import csv
import io
import json
import os
import re
import sys
import urllib.request
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import run_local_services as r  # noqa: E402

ROOT = r.ROOT
CSV_URL = "https://www.niftyindices.com/IndexConstituent/ind_nifty100list.csv"
# Used only if the official list can't be downloaded. Names missing from Kite are skipped.
FALLBACK = """ADANIENT ADANIPORTS APOLLOHOSP ASIANPAINT AXISBANK BAJAJ-AUTO BAJFINANCE BAJAJFINSV BEL BHARTIARTL
CIPLA COALINDIA DRREDDY EICHERMOT ETERNAL GRASIM HCLTECH HDFCBANK HDFCLIFE HEROMOTOCO HINDALCO HINDUNILVR
ICICIBANK INDUSINDBK INFY ITC JIOFIN JSWSTEEL KOTAKBANK LT M&M MARUTI NESTLEIND NTPC ONGC POWERGRID RELIANCE
SBILIFE SBIN SHRIRAMFIN SUNPHARMA TATACONSUM TATAMOTORS TATASTEEL TCS TECHM TITAN TRENT ULTRACEMCO WIPRO
ABB ADANIGREEN ADANIPOWER AMBUJACEM BAJAJHLDNG BANKBARODA BOSCHLTD BRITANNIA CANBK CGPOWER CHOLAFIN DABUR
DIVISLAB DLF DMART GAIL GODREJCP HAL HAVELLS HYUNDAI ICICIGI ICICIPRULI INDHOTEL INDIGO IOC IRFC JINDALSTEL
JSWENERGY LICI LODHA LTIM MAZDOCK MOTHERSON NAUKRI PFC PIDILITIND PNB RECLTD SHREECEM SIEMENS SWIGGY TATAPOWER
TORNTPHARM TVSMOTOR UNITDSPR VBL VEDL ZYDUSLIFE""".split()


def official_list() -> dict[str, str]:
    try:
        req = urllib.request.Request(CSV_URL, headers={"User-Agent": "Mozilla/5.0"})
        text = urllib.request.urlopen(req, timeout=20).read().decode("utf-8-sig")
        rows = list(csv.DictReader(io.StringIO(text)))
        out = {row["Symbol"].strip(): row["Company Name"].strip() for row in rows if row.get("Symbol")}
        if len(out) >= 90:
            print(f"Downloaded the official Nifty 100 list ({len(out)} shares).")
            return out
    except Exception as e:  # noqa: BLE001
        print(f"Could not download the official list ({e}). Using the built-in list.")
    return {s: s for s in FALLBACK}


async def insert(rows: list[dict]) -> int:
    from sqlalchemy import select

    from app.db.session import SessionLocal, engine
    from app.models import Instrument
    from app.models.enums import AssetClass, MarginCalcMode, SwapMode, SymbolTradeMode

    added = 0
    try:
        async with SessionLocal() as s, s.begin():
            have = set((await s.scalars(select(Instrument.source_symbol))).all())
            have_sym = set((await s.scalars(select(Instrument.symbol))).all())
            for i, x in enumerate(rows):
                if x["source"] in have or x["symbol"] in have_sym:
                    continue
                s.add(Instrument(
                    symbol=x["symbol"], source_symbol=x["source"], description=x["name"][:128],
                    asset_class=AssetClass.STOCK, base_currency="INR", profit_currency="INR", margin_currency="INR",
                    digits=2, point=Decimal("0.01"), tick_size=Decimal("0.05"), contract_size=Decimal("1"),
                    volume_min=Decimal("1"), volume_max=Decimal("100000"), volume_step=Decimal("1"),
                    margin_calc_mode=MarginCalcMode.CFD, margin_rate=Decimal("1"), swap_mode=SwapMode.DISABLED,
                    triple_swap_day=0, trade_mode=SymbolTradeMode.DISABLED, stale_after_ms=10000,
                    max_tick_jump_pct=Decimal("5"), sort_order=1000 + i, is_active=True))
                added += 1
    finally:
        await engine.dispose()
    return added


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
    try:
        nse = {i["tradingsymbol"] for i in kite.instruments("NSE") if i["instrument_type"] == "EQ"}
    except Exception as e:  # noqa: BLE001
        print(f"Kite said: {e}\nRun 'Kite login.cmd' again, then retry.")
        return 1

    wanted = official_list()
    keep = {s: n for s, n in wanted.items() if s in nse}
    for s in wanted:
        if s not in nse:
            print(f"  skipped {s}: not found on Kite NSE")
    rows = [{"source": s, "symbol": re.sub(r"[^A-Z0-9]", "", s.upper())[:32], "name": n}
            for s, n in keep.items()]
    (ROOT / "infra" / "kite_stocks.txt").write_text("\n".join(keep))

    os.environ.update(r.environment(gw_env))
    sys.path.insert(0, str(ROOT / "backend"))
    added = asyncio.run(insert(rows))
    print(f"\nSUCCESS: {added} new shares added, {len(rows) - added} already there.")
    print("Now close and restart 'Start KT5 services.cmd' and 'Start Kite feed.cmd'.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
