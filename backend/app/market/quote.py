"""Raw (pre-markup) quote produced by the gateway and shared through Redis.

Prices are Decimal in Python and strings on the wire / in Redis. Never float.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum

import orjson

QUOTE_KEY = "kt5:quote:{symbol}"
TICKS_CHANNEL = "kt5:ticks"
STATUS_CHANNEL = "kt5:quote-status"
# unchanged-quote liveness: {"s": [symbols], "r": received_ms}. Not ticks: no price.
KEEPALIVE_CHANNEL = "kt5:quote-keepalive"
QUOTE_KEY_PATTERN = "kt5:quote:*"


class QuoteStatus(StrEnum):
    """Execution may use a quote ONLY when status is OK."""

    OK = "OK"
    SUSPECT = "SUSPECT"  # a price jump is held by the spike filter, awaiting confirmation
    STALE = "STALE"  # no live price


def quote_key(symbol: str) -> str:
    return QUOTE_KEY.format(symbol=symbol)


@dataclass(frozen=True, slots=True)
class Quote:
    instrument_id: int
    symbol: str  # KT5 symbol (not the broker's source symbol)
    bid: Decimal
    ask: Decimal
    high: Decimal | None
    low: Decimal | None
    source_ts_ms: int  # tick time, UTC ms
    received_ts_ms: int  # gateway receive time, UTC ms
    sequence: int

    def to_redis_hash(self) -> dict[str, str]:
        return {
            "bid": str(self.bid),
            "ask": str(self.ask),
            "high": "" if self.high is None else str(self.high),
            "low": "" if self.low is None else str(self.low),
            "ts": str(self.source_ts_ms),
            "rts": str(self.received_ts_ms),
            "seq": str(self.sequence),
            "status": QuoteStatus.OK.value,
        }

    def to_wire(self) -> bytes:
        return orjson.dumps(
            {
                "s": self.symbol,
                "b": str(self.bid),
                "a": str(self.ask),
                "h": None if self.high is None else str(self.high),
                "l": None if self.low is None else str(self.low),
                "t": self.source_ts_ms,
                "r": self.received_ts_ms,
                "q": self.sequence,
            }
        )

    @classmethod
    def from_redis_hash(cls, instrument_id: int, symbol: str, h: dict[str, str]) -> Quote:
        return cls(
            instrument_id=instrument_id,
            symbol=symbol,
            bid=Decimal(h["bid"]),
            ask=Decimal(h["ask"]),
            high=Decimal(h["high"]) if h.get("high") else None,
            low=Decimal(h["low"]) if h.get("low") else None,
            source_ts_ms=int(h["ts"]),
            received_ts_ms=int(h["rts"]),
            sequence=int(h["seq"]),
        )
