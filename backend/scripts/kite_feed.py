"""Live NIFTY, BANKNIFTY and MCX gold and silver futures (current contracts) plus Nifty shares from Zerodha Kite Connect -> KT5 gateway.

Speaks KT5 Bridge Protocol v1 (same as bridge_sim.py), so the gateway, charts,
Market Watch and stale checks work unchanged. Read-only: it never places orders.

    pip install kiteconnect orjson
    set KITE_API_KEY=...        (Windows; use `export` on Linux/Mac)
    set KITE_ACCESS_TOKEN=...   (new one every morning, see docs below)
    python scripts/kite_feed.py --key kt5b_...  [--host 127.0.0.1 --port 7400]

The Kite access token expires every day (~6 AM IST). Log in to Kite, get a new
token, update KITE_ACCESS_TOKEN and restart this script.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import ssl
import struct
import time
from datetime import date
from decimal import ROUND_HALF_EVEN, Decimal
from pathlib import Path

import orjson

SYMBOL = "NIFTY-I"  # must equal instruments.source_symbol for NIFTY
Q = Decimal("0.01")


SAVED = Path(__file__).resolve().parents[2] / "infra" / "kite.env"


def load_saved() -> dict:
    try:
        return orjson.loads(SAVED.read_bytes())
    except (OSError, ValueError):
        return {}


def frame(obj: dict) -> bytes:
    payload = orjson.dumps(obj)
    return struct.pack(">I", len(payload)) + payload


async def read_frame(reader: asyncio.StreamReader) -> dict:
    (n,) = struct.unpack(">I", await reader.readexactly(4))
    return orjson.loads(await reader.readexactly(n))


# feed symbol (instruments.source_symbol) -> (Kite exchange, Kite name)
FUTURES = {
    "NIFTY-I": ("NFO", "NIFTY"),
    "BANKNIFTY-I": ("NFO", "BANKNIFTY"),
    "GOLD-I": ("MCX", "GOLD"),
    "GOLDM-I": ("MCX", "GOLDM"),
    "SILVER-I": ("MCX", "SILVER"),
    "SILVERM-I": ("MCX", "SILVERM"),
    "CRUDEOIL-I": ("MCX", "CRUDEOIL"),
    "CRUDEOILM-I": ("MCX", "CRUDEOILM"),
    "NATURALGAS-I": ("MCX", "NATURALGAS"),
    "COPPER-I": ("MCX", "COPPER"),
    "ALUMINIUM-I": ("MCX", "ALUMINIUM"),
    "SENSEX-I": ("BFO", "SENSEX"),
}


def current_contracts(kite) -> dict[int, str]:
    """Nearest non-expired future of each name in FUTURES -> {instrument_token: feed symbol}."""
    today = date.today()
    out: dict[int, str] = {}
    cache: dict[str, list] = {}
    for sym, (exchange, name) in FUTURES.items():
        if exchange not in cache:
            cache[exchange] = kite.instruments(exchange)
        futs = [i for i in cache[exchange]
                if i["name"] == name and i["instrument_type"] == "FUT" and i["expiry"] >= today]
        if not futs:
            print(f"WARNING: no {name} future found on {exchange}; {sym} will stay empty.")
            continue
        c = min(futs, key=lambda i: i["expiry"])
        out[c["instrument_token"]] = sym
        print(f"Feeding {c['tradingsymbol']} (token {c['instrument_token']}) as {sym}")
    if not out:
        raise SystemExit("No futures found. Check the Kite login/token.")
    return out


def px(v) -> str:
    return str(Decimal(str(v)).quantize(Q, ROUND_HALF_EVEN))


def to_item(seq: int, t: dict, symbol: str = SYMBOL) -> list | None:
    last = t.get("last_price") or 0
    depth = t.get("depth") or {}
    bid = (depth.get("buy") or [{}])[0].get("price") or last
    ask = (depth.get("sell") or [{}])[0].get("price") or last
    if not bid or not ask:
        return None
    if ask < bid:  # crossed book (auction / glitch): fall back to last price
        bid = ask = last
    ohlc = t.get("ohlc") or {}
    hi, lo = ohlc.get("high"), ohlc.get("low")
    return [seq, symbol, px(bid), px(ask), px(hi) if hi else "", px(lo) if lo else "",
            int(time.time() * 1000), 0]


async def run(args: argparse.Namespace) -> None:
    from kiteconnect import KiteConnect, KiteTicker

    saved = load_saved()
    api_key = os.environ.get("KITE_API_KEY") or saved.get("KITE_API_KEY")
    token = os.environ.get("KITE_ACCESS_TOKEN") or saved.get("KITE_ACCESS_TOKEN")
    if not api_key or not token:
        raise SystemExit("No Kite login found. Run 'Kite login.cmd' first.")
    if saved.get("KITE_TOKEN_DATE") not in (None, date.today().isoformat()) and not os.environ.get("KITE_ACCESS_TOKEN"):
        raise SystemExit("The saved Kite login is from an earlier day. Run 'Kite login.cmd' again.")
    kite = KiteConnect(api_key=api_key)
    kite.set_access_token(token)
    names = current_contracts(kite)
    n_futures = len(names)
    stocks_file = SAVED.parent / "kite_stocks.txt"
    if stocks_file.is_file():
        want = set(stocks_file.read_text().split())
        for i in kite.instruments("NSE"):
            if i["tradingsymbol"] in want and i["instrument_type"] == "EQ":
                names[i["instrument_token"]] = i["tradingsymbol"]
        print(f"Feeding {len(names) - n_futures} shares")
    tokens = list(names)
    rolled = {"day": date.today()}

    def roll_if_new_day() -> None:
        """After midnight, move futures to the nearest non-expired contract (drops an expired one)."""
        if date.today() == rolled["day"]:
            return
        rolled["day"] = date.today()
        try:
            fresh = current_contracts(kite)
        except SystemExit:
            return
        old_fut = [t for t, s_ in names.items() if s_ in FUTURES]
        if set(old_fut) == set(fresh):
            return
        for t in old_fut:
            names.pop(t, None)
        names.update(fresh)
        tokens[:] = list(names)
        try:
            ticker.unsubscribe(old_fut)
            ticker.subscribe(list(fresh))
            ticker.set_mode(ticker.MODE_FULL, list(fresh))
        except Exception as e:  # noqa: BLE001
            print(f"could not switch contracts live ({e}); restart the feed")

    options_file = SAVED.parent / "kite_options.json"
    seen_opts = {"mtime": 0.0}

    def pick_up_options() -> None:
        """Subscribe to the option strikes that 'Options.cmd' keeps up to date (infra\\kite_options.json)."""
        try:
            m = options_file.stat().st_mtime
            if m == seen_opts["mtime"]:
                return
            seen_opts["mtime"] = m
            wanted = {int(t["t"] if isinstance(t, dict) else t): sym
                      for sym, t in orjson.loads(options_file.read_bytes()).items()}
        except (OSError, ValueError):
            return
        new = [t for t in wanted if t not in names]
        names.update({t: wanted[t] for t in new})
        if not new:
            return
        tokens[:] = list(names)
        if state["connected"]:
            try:
                ticker.subscribe(new)
                ticker.set_mode(ticker.MODE_FULL, new)
            except Exception as e:  # noqa: BLE001
                print(f"could not add option strikes live ({e}); restart the feed")
        print(f"Feeding {len(new)} new option strikes ({len(wanted)} in all)")

    loop = asyncio.get_running_loop()
    queue: asyncio.Queue = asyncio.Queue(maxsize=5000)
    state = {"connected": False}

    ticker = KiteTicker(api_key, token)

    def on_ticks(ws, ticks):  # runs in KiteTicker's thread
        for t in ticks:
            loop.call_soon_threadsafe(lambda t=t: queue.full() or queue.put_nowait(t))

    def on_connect(ws, _resp):
        state["connected"] = True
        ws.subscribe(tokens)
        ws.set_mode(ws.MODE_FULL, tokens)

    def on_close(ws, code, reason):
        state["connected"] = False
        print(f"Kite feed closed: {code} {reason}")

    ticker.on_ticks, ticker.on_connect, ticker.on_close = on_ticks, on_connect, on_close
    pick_up_options()
    ticker.connect(threaded=True)  # auto-reconnects on its own

    tls = ssl.create_default_context(cafile=args.cafile) if args.tls else None
    while True:  # reconnect loop to the KT5 gateway
        try:
            reader, writer = await asyncio.open_connection(
                args.host, args.port, ssl=tls,
                server_hostname=(args.server_name or args.host) if tls else None)
            session = int(time.time() * 1000)
            seq = session * 1_000_000
            writer.write(frame({"type": "hello", "v": 1, "source": args.source, "key": args.key,
                                "session": session, "tz_offset_s": 0,
                                "terminal": {"company": "Zerodha Kite", "server": "kite-ws", "build": 0,
                                             "connected": True},
                                "symbols": [SYMBOL]}))
            await writer.drain()
            reply = await read_frame(reader)
            if reply.get("type") != "welcome":
                raise SystemExit(f"gateway refused: {reply}")
            print("connected to KT5 gateway")
            last_hb = 0.0
            last: dict[str, list] = {}  # symbol -> last real tick item
            last_at: dict[str, float] = {}
            while True:
                items: list[list] = []
                try:
                    t = await asyncio.wait_for(queue.get(), timeout=0.5)
                    batch = [t]
                    while len(batch) < 200 and not queue.empty():
                        batch.append(queue.get_nowait())
                    for t in batch:
                        sym = names.get(t.get("instrument_token"))
                        seq += 1
                        item = to_item(seq, t, sym) if sym else None
                        if item:
                            items.append(item)
                            last[sym], last_at[sym] = item, time.monotonic()
                except asyncio.TimeoutError:
                    pass
                now = time.monotonic()
                roll_if_new_day()
                if now - last_hb >= 1:
                    pick_up_options()
                    # Quiet-but-live shares: re-send the unchanged quote (refresh=1) so they don't go STALE.
                    for sym, it in last.items():
                        if 1 <= now - last_at[sym] < 30:
                            seq += 1
                            items.append([seq, sym, it[2], it[3], it[4], it[5], it[6], 1])
                    seq += 1
                    writer.write(frame({"type": "hb", "seq": seq, "t": int(time.time() * 1000),
                                        "connected": state["connected"], "tz": 0}))
                    last_hb = now
                for k in range(0, len(items), 200):
                    writer.write(frame({"type": "ticks", "q": items[k:k + 200]}))
                await writer.drain()
        except (ConnectionError, asyncio.IncompleteReadError, OSError) as e:
            print(f"gateway connection lost ({e}); retrying in 3 s")
            await asyncio.sleep(3)


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=7400)
    p.add_argument("--tls", action="store_true")
    p.add_argument("--cafile")
    p.add_argument("--server-name")
    p.add_argument("--source", default="kite-feed-1")
    p.add_argument("--key", help="KT5 bridge API key (kt5b_...); optional if saved by 'Kite login.cmd'")
    args = p.parse_args()
    args.key = args.key or load_saved().get("KT5_BRIDGE_KEY")
    if not args.key:
        raise SystemExit("No KT5 key. Run 'Kite login.cmd' first.")
    try:
        asyncio.run(run(args))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
