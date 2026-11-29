from __future__ import annotations

import asyncio
from decimal import Decimal

import orjson

from app.market.pricing import PricingTable, RawQuote, SymbolPricing
from app.market.quote import QuoteStatus

STD, VIP = 1, 2
NOW = 1_764_300_000_000


def sp(symbol: str, digits: int = 5, markup: int = 0, min_spread: int = 0, enabled: bool = True,
       stale_ms: int = 3000, iid: int = 1, order: int = 0) -> SymbolPricing:
    return SymbolPricing(instrument_id=iid, symbol=symbol, description=symbol, digits=digits,
                         markup_points=markup, min_spread_points=min_spread, stale_after_ms=stale_ms,
                         enabled=enabled, sort_order=order)


def table() -> PricingTable:
    """STANDARD: +10 pts on EURUSD; VIP: raw, and GBPUSD disabled for VIP."""
    return PricingTable(
        {
            STD: {"EURUSD": sp("EURUSD", markup=10, iid=1, order=1),
                  "GBPUSD": sp("GBPUSD", markup=12, iid=2, order=2),
                  "USDJPY": sp("USDJPY", digits=3, markup=6, iid=3, order=3)},
            VIP: {"EURUSD": sp("EURUSD", markup=0, iid=1),
                  "GBPUSD": sp("GBPUSD", markup=0, enabled=False, iid=2)},
        },
        {"STANDARD-USD": STD, "VIP": VIP},
    )


def raw(symbol: str = "EURUSD", bid: str = "1.08000", ask: str = "1.08002", rts: int = NOW, seq: int = 1,
        status: QuoteStatus = QuoteStatus.OK, high: str | None = None, low: str | None = None) -> RawQuote:
    return RawQuote(symbol, Decimal(bid), Decimal(ask), Decimal(high) if high else None,
                    Decimal(low) if low else None, rts, rts, seq, status)


def tick_msg(symbol: str = "EURUSD", bid: str = "1.08000", ask: str = "1.08002", r: int = NOW,
             q: int = 1) -> dict:
    return {"s": symbol, "b": bid, "a": ask, "h": None, "l": None, "t": r, "r": r, "q": q}


class FakeWS:
    """WebSocketLike backed by queues. `slow=True` makes send_text hang forever."""

    def __init__(self, slow: bool = False) -> None:
        self.inbox: asyncio.Queue[str] = asyncio.Queue()
        self.sent: list[dict] = []
        self.closed = False
        self.slow = slow
        self._sent_event = asyncio.Event()

    async def send_text(self, data: str) -> None:
        if self.slow and self.sent:  # let the welcome through, then stall
            await asyncio.Event().wait()
        self.sent.append(orjson.loads(data))
        self._sent_event.set()

    async def receive_text(self) -> str:
        msg = await self.inbox.get()
        if msg == "__disconnect__":
            raise ConnectionError("client gone")
        return msg

    async def close(self, code: int = 1000, reason: str | None = None) -> None:
        self.closed = True

    def client(self, obj: dict) -> None:
        self.inbox.put_nowait(orjson.dumps(obj).decode())

    def of_type(self, t: str) -> list[dict]:
        return [m for m in self.sent if m.get("t") == t]

    def quotes(self) -> list[dict]:
        return [e for m in self.of_type("q") for e in m["q"]]
