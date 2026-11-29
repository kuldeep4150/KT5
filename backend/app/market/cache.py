"""In-process latest-quote cache, fed by the gateway's Redis outputs.

Sources (docs/bridge-protocol.md):
  kt5:quote:{SYMBOL} hashes   bootstrap snapshot
  kt5:ticks                   price changes   -> quote replaced, status OK
  kt5:quote-keepalive         unchanged quote -> received time refreshed, status OK
  kt5:quote-status            OK / SUSPECT / STALE transitions

Bootstrap subscribes FIRST, then reads the hashes, then applies the buffered
messages in order, so nothing published in between is lost.

Fail-safe: if the Redis subscription breaks, every quote is marked STALE until
it is re-established. Consumers must never trade on a frozen cache (they also
check quote age, which catches a subscription that dies silently).

Freshness is measured on THIS process's monotonic clock, at the moment a tick
or keepalive arrives (`age_ms`), never from the gateway's timestamps: another
host's clock running ahead, or a wall-clock step, must not make a frozen quote
look fresh. Messages are applied in arrival order (Redis preserves publish
order), so no timestamp-based "older" filter is needed or wanted: after a clock
step-back such a filter would silently discard every new tick.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import Callable, Iterable
from decimal import Decimal, InvalidOperation
from typing import Any

import orjson
from redis.asyncio import Redis

from app.market.pricing import RawQuote
from app.market.quote import (
    KEEPALIVE_CHANNEL,
    QUOTE_KEY_PATTERN,
    STATUS_CHANNEL,
    TICKS_CHANNEL,
    QuoteStatus,
)

log = logging.getLogger(__name__)

Listener = Callable[[RawQuote], None]


def _monotonic_ms() -> int:
    return time.monotonic_ns() // 1_000_000


def _wall_ms() -> int:
    return time.time_ns() // 1_000_000


def _dec(v: Any) -> Decimal | None:
    if v is None or v == "":
        return None
    return Decimal(v)


class QuoteCache:
    def __init__(self, clock_ms: Callable[[], int] = _monotonic_ms) -> None:
        self._q: dict[str, RawQuote] = {}
        self._rx: dict[str, int] = {}  # symbol -> local monotonic ms of the last tick/keepalive
        self._listeners: list[Listener] = []
        self._clock = clock_ms
        self.connected = False  # live subscription to Redis

    def age_ms(self, symbol: str) -> int | None:
        """Milliseconds since this process last heard the symbol was live."""
        rx = self._rx.get(symbol)
        return None if rx is None else self._clock() - rx

    # ------------------------------------------------------------ reads
    def get(self, symbol: str) -> RawQuote | None:
        return self._q.get(symbol)

    def all(self) -> list[RawQuote]:
        return list(self._q.values())

    def add_listener(self, fn: Listener) -> None:
        self._listeners.append(fn)

    # ------------------------------------------------------------ updates
    def _set(self, q: RawQuote, *, notify: bool = True) -> None:
        self._q[q.symbol] = q
        if not notify:
            return
        for fn in self._listeners:
            try:
                fn(q)
            except Exception:
                log.exception("quote listener failed")

    def apply_tick(self, m: dict[str, Any]) -> None:
        self._rx[m["s"]] = self._clock()
        self._set(RawQuote(
            symbol=m["s"], bid=Decimal(m["b"]), ask=Decimal(m["a"]), high=_dec(m.get("h")),
            low=_dec(m.get("l")), source_ts_ms=m["t"], received_ts_ms=m["r"], sequence=m["q"],
            status=QuoteStatus.OK,  # the gateway publishes only accepted, un-held prices
        ))

    def apply_keepalive(self, symbols: Iterable[str], received_ms: int) -> None:
        for s in symbols:
            cur = self._q.get(s)
            if cur is None:
                continue
            self._rx[s] = self._clock()
            # Listeners (e.g. WebSocket clients) only care about price/status changes;
            # a keepalive that changes neither must not re-push an identical quote.
            self._set(RawQuote(cur.symbol, cur.bid, cur.ask, cur.high, cur.low, cur.source_ts_ms,
                               received_ms, cur.sequence, QuoteStatus.OK),
                      notify=cur.status != QuoteStatus.OK)

    def apply_status(self, symbol: str, status: QuoteStatus) -> None:
        cur = self._q.get(symbol)
        if cur is None or cur.status == status:
            return
        self._set(RawQuote(cur.symbol, cur.bid, cur.ask, cur.high, cur.low, cur.source_ts_ms,
                           cur.received_ts_ms, cur.sequence, status))

    def apply_hash(self, symbol: str, h: dict[str, str]) -> None:
        if "bid" not in h:
            return  # status-only hash: the gateway marked it STALE before any price arrived
        try:
            q = RawQuote(
                symbol=symbol, bid=Decimal(h["bid"]), ask=Decimal(h["ask"]), high=_dec(h.get("high")),
                low=_dec(h.get("low")), source_ts_ms=int(h["ts"]), received_ts_ms=int(h["rts"]),
                sequence=int(h["seq"]), status=QuoteStatus(h.get("status", "STALE")),
            )
        except (KeyError, ValueError, InvalidOperation):
            log.warning("ignoring malformed quote hash for %s: %s", symbol, h)
            return
        # Only bootstrap crosses clock domains: estimate the quote's age from the
        # gateway's stamp once; every later tick/keepalive uses the local clock.
        self._rx[symbol] = self._clock() - max(0, _wall_ms() - q.received_ts_ms)
        self._set(q)

    def expire(self, stale_after_ms: Callable[[str], int | None]) -> None:
        """Mark quotes STALE locally when they outlive `stale_after_ms`, so what
        clients SEE matches what the engine may USE, even if the gateway's status
        messages never arrive (e.g. a silently dead subscription)."""
        for q in list(self._q.values()):
            limit = stale_after_ms(q.symbol)
            age = self.age_ms(q.symbol)
            if q.status != QuoteStatus.STALE and limit is not None and age is not None and age > limit:
                self.apply_status(q.symbol, QuoteStatus.STALE)

    async def expiry_loop(self, stale_after_ms: Callable[[str], int | None],
                          interval_s: float = 0.25) -> None:
        while True:
            try:
                self.expire(stale_after_ms)
            except Exception:
                log.exception("quote expiry failed")
            await asyncio.sleep(interval_s)

    def mark_all_stale(self) -> None:
        for q in list(self._q.values()):
            self.apply_status(q.symbol, QuoteStatus.STALE)

    def handle_message(self, channel: str, data: bytes) -> None:
        m = orjson.loads(data)
        if channel == TICKS_CHANNEL:
            self.apply_tick(m)
        elif channel == KEEPALIVE_CHANNEL:
            self.apply_keepalive(m["s"], m["r"])
        elif channel == STATUS_CHANNEL:
            self.apply_status(m["s"], QuoteStatus(m["status"]))

    # ------------------------------------------------------------ redis loop
    async def run(self, redis: Redis, *, max_backoff_s: float = 10.0,
                  on_ready: Callable[[], None] | None = None) -> None:
        backoff = min(0.5, max_backoff_s)
        while True:
            pubsub = None
            try:
                pubsub = redis.pubsub()  # inside the try: failure here must retry, not kill the task
                await pubsub.subscribe(TICKS_CHANNEL, KEEPALIVE_CHANNEL, STATUS_CHANNEL)
                await self._bootstrap(redis)
                self.connected = True
                backoff = min(0.5, max_backoff_s)
                log.info("quote cache live (%d symbols)", len(self._q))
                if on_ready:
                    on_ready()
                async for msg in pubsub.listen():
                    if msg.get("type") != "message":
                        continue
                    ch = msg["channel"].decode() if isinstance(msg["channel"], bytes) else msg["channel"]
                    try:
                        self.handle_message(ch, msg["data"])
                    except Exception:
                        log.exception("bad message on %s: %r", ch, msg["data"])
                raise ConnectionError("redis subscription ended")
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("quote cache lost redis; all quotes STALE, retrying in %.1fs", backoff)
            finally:
                self.connected = False
                self.mark_all_stale()
                if pubsub is not None:
                    with contextlib.suppress(Exception):
                        await pubsub.aclose()
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, max_backoff_s)

    async def _bootstrap(self, redis: Redis) -> None:
        async for key in redis.scan_iter(match=QUOTE_KEY_PATTERN, count=500):
            k = key.decode() if isinstance(key, bytes) else key
            raw = await redis.hgetall(k)
            h = {(a.decode() if isinstance(a, bytes) else a): (b.decode() if isinstance(b, bytes) else b)
                 for a, b in raw.items()}
            self.apply_hash(k.split(":", 2)[2], h)
