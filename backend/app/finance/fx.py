"""Currency conversion for margin and P&L (e.g. JPY profit -> USD account).

Rates come from the live feed's RAW mid prices (before markup): conversion
values the house's own exposure, so it shouldn't carry the client spread.
Resolution order for 1 unit of A in B:
  A == B                -> 1
  USD <-> INR           -> fixed 100 rupees per dollar (never from a feed)
  pair A/B (base A)     -> mid
  pair B/A              -> 1 / mid
  via USD               -> (A in USD) * (USD in B)
USC (cent) is not traded: USD amounts are scaled by 100 at the edges.
A missing rate returns None: callers must refuse (never guess a rate).
"""

from __future__ import annotations

from collections.abc import Callable
from decimal import Decimal
from typing import Protocol

from app.finance.money import USC_PER_USD

USD = "USD"
USC = "USC"
INR = "INR"
INR_PER_USD = Decimal(100)  # fixed house rate: 1 USD = 100 INR, always (no live quote is used)
_TWO = Decimal(2)


class RateSource(Protocol):
    def mid(self, base: str, quote: str) -> Decimal | None:
        """Mid price of the instrument with this base/quote, or None if not quoted."""
        ...


def rate(src: RateSource, from_ccy: str, to_ccy: str) -> Decimal | None:
    """How many `to_ccy` one `from_ccy` is worth."""
    if from_ccy == to_ccy:
        return Decimal(1)
    if (from_ccy, to_ccy) == (USD, INR):
        return INR_PER_USD
    if (from_ccy, to_ccy) == (INR, USD):
        return Decimal(1) / INR_PER_USD
    if to_ccy == USC:
        r = rate(src, from_ccy, USD)
        return None if r is None else r * USC_PER_USD
    if from_ccy == USC:
        r = rate(src, USD, to_ccy)
        return None if r is None else r / USC_PER_USD
    direct = src.mid(from_ccy, to_ccy)
    if direct is not None and direct > 0:
        return direct
    inverse = src.mid(to_ccy, from_ccy)
    if inverse is not None and inverse > 0:
        return Decimal(1) / inverse
    if USD not in (from_ccy, to_ccy):
        a, b = rate(src, from_ccy, USD), rate(src, USD, to_ccy)
        if a is not None and b is not None:
            return a * b
    return None


def convert(src: RateSource, amount: Decimal, from_ccy: str, to_ccy: str) -> Decimal | None:
    r = rate(src, from_ccy, to_ccy)
    return None if r is None else amount * r


class StaticRates:
    """Fixed mids, e.g. {("USD", "JPY"): Decimal("150")}. For tests and tools."""

    def __init__(self, mids: dict[tuple[str, str], Decimal]) -> None:
        self._m = mids

    def mid(self, base: str, quote: str) -> Decimal | None:
        return self._m.get((base, quote))


class LiveRates:
    """Mids from the quote cache. `pairs` maps (base, quote) -> KT5 symbol.

    By default a STALE conversion quote is NOT used: margin or P&L for e.g. a JPY
    instrument must not be computed from a USDJPY price that stopped hours ago,
    even when the traded symbol itself is live. `allow_stale=True` is for DISPLAY
    only (the terminal still shows weekend P&L at the last price).
    """

    def __init__(self, quote: Callable[[str], object | None], pairs: dict[tuple[str, str], str], *,
                 allow_stale: bool = False) -> None:
        self._quote = quote
        self._pairs = pairs
        self._allow_stale = allow_stale

    def mid(self, base: str, quote: str) -> Decimal | None:
        symbol = self._pairs.get((base, quote))
        if symbol is None:
            return None
        q = self._quote(symbol)
        if q is None:
            return None
        if not self._allow_stale and getattr(q, "status", None) == "STALE":
            return None
        return (q.bid + q.ask) / _TWO  # type: ignore[attr-defined]
