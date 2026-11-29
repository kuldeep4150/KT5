"""Simulated price bridge speaking KT5 Bridge Protocol v1 (no MT5 needed).

    python scripts/bridge_sim.py --key kt5b_... [--source mt5-feed-1] [--rate 20]

Random-walks the 8 default symbols and streams ticks + heartbeats, exactly as
KT5_PRICE_BRIDGE.mq5 would. For development and demos only.
"""

from __future__ import annotations

import argparse
import asyncio
import random
import ssl
import struct
import time
from decimal import ROUND_HALF_EVEN, Decimal

import orjson

START = {  # symbol: (mid, digits, typical spread in points)
    "EURUSD": ("1.08500", 5, 8), "GBPUSD": ("1.26500", 5, 12), "USDJPY": ("151.500", 3, 10),
    "USDCHF": ("0.88200", 5, 12), "USDCAD": ("1.36500", 5, 14), "AUDUSD": ("0.65500", 5, 10),
    "NZDUSD": ("0.59500", 5, 15), "XAUUSD": ("2650.00", 2, 25),
}


def frame(obj: dict) -> bytes:
    payload = orjson.dumps(obj)
    return struct.pack(">I", len(payload)) + payload


async def read_frame(reader: asyncio.StreamReader) -> dict:
    (n,) = struct.unpack(">I", await reader.readexactly(4))
    return orjson.loads(await reader.readexactly(n))


async def run(args: argparse.Namespace) -> None:
    tls = ssl.create_default_context(cafile=args.cafile) if args.tls else None  # always verifies
    reader, writer = await asyncio.open_connection(
        args.host, args.port, ssl=tls, server_hostname=(args.server_name or args.host) if tls else None)
    session = int(time.time() * 1000)
    seq = session * 1_000_000
    writer.write(frame({"type": "hello", "v": 1, "source": args.source, "key": args.key,
                        "session": session, "tz_offset_s": 0,
                        "terminal": {"company": "KT5 simulator", "server": "sim", "build": 0,
                                     "connected": True},
                        "symbols": list(START)}))
    await writer.drain()
    reply = await read_frame(reader)
    if reply.get("type") != "welcome":
        raise SystemExit(f"gateway refused: {reply}")
    print("connected:", reply)

    mids = {s: Decimal(m) for s, (m, _, _) in START.items()}
    day_hi, day_lo = dict(mids), dict(mids)
    last_hb = 0.0
    last_glitch = time.monotonic()
    sent = 0
    while True:
        items = []
        for sym, (_, digits, spread_pts) in START.items():
            # per-symbol tick probability for this 50 ms cycle
            if random.random() > args.rate * 0.05 / len(START):
                continue
            point = Decimal(1).scaleb(-digits)
            mids[sym] += point * random.randint(-6, 6)
            half = point * spread_pts / 2
            q = Decimal(1).scaleb(-digits)
            bid = (mids[sym] - half).quantize(q, ROUND_HALF_EVEN)
            ask = (mids[sym] + half).quantize(q, ROUND_HALF_EVEN)
            day_hi[sym], day_lo[sym] = max(day_hi[sym], bid), min(day_lo[sym], bid)
            seq += 1
            items.append([seq, sym, str(bid), str(ask), str(day_hi[sym].quantize(q)),
                          str(day_lo[sym].quantize(q)), int(time.time() * 1000), 0])
        if args.glitch_every and time.monotonic() - last_glitch >= args.glitch_every:
            # one bad print at 10% of the real price; the gateway's spike filter must hold it
            last_glitch = time.monotonic()
            sym = random.choice(list(START))
            digits = START[sym][1]
            q = Decimal(1).scaleb(-digits)
            bad = (mids[sym] / 10).quantize(q, ROUND_HALF_EVEN)
            seq += 1
            items.append([seq, sym, str(bad), str(bad + q), "", "", int(time.time() * 1000), 0])
            print(f"\ninjected glitch {sym} @ {bad}", flush=True)
        if items:
            writer.write(frame({"type": "ticks", "q": items}))
            sent += len(items)
        now = time.monotonic()
        if now - last_hb >= 1:
            seq += 1
            writer.write(frame({"type": "hb", "seq": seq, "t": int(time.time() * 1000),
                                "connected": True, "tz": 0}))
            last_hb = now
            print(f"\rticks sent: {sent}", end="", flush=True)
        await writer.drain()
        await asyncio.sleep(0.05)


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=7400)
    p.add_argument("--tls", action="store_true", help="connect with TLS and verify the gateway certificate")
    p.add_argument("--cafile", help="PEM certificate to trust (for a self-signed or private-CA gateway)")
    p.add_argument("--server-name", help="name expected in the certificate, if it differs from --host")
    p.add_argument("--source", default="mt5-feed-1")
    p.add_argument("--key", required=True)
    p.add_argument("--rate", type=float, default=20, help="approx ticks/s across all symbols")
    p.add_argument("--glitch-every", type=float, default=0,
                   help="inject a bad tick (10%% of price) every N seconds, to exercise the spike filter")
    try:
        asyncio.run(run(p.parse_args()))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
