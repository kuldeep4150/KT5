"""The ONE place that decides whether a price may be used for execution.

Phase F/G (market orders, SL/TP, pending triggers, stop-out) must obtain
prices only through `PriceService.executable`. It never raises for a bad
price or configuration: the engine always gets a quote or a rejection.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum

from app.market.cache import QuoteCache
from app.market.pricing import PricedQuote, PricingTable, apply_markup
from app.market.quote import QuoteStatus

log = logging.getLogger(__name__)


class PriceRejection(StrEnum):
    UNKNOWN_SYMBOL = "UNKNOWN_SYMBOL"
    SYMBOL_DISABLED = "SYMBOL_DISABLED"
    NO_PRICE = "NO_PRICE"
    PRICE_STALE = "PRICE_STALE"
    PRICE_SUSPECT = "PRICE_SUSPECT"
    # the quote can't be priced with the current config (e.g. digits changed while
    # quotes were cached, or a markup larger than the price)
    PRICING_ERROR = "PRICING_ERROR"


@dataclass(frozen=True, slots=True)
class PriceResult:
    quote: PricedQuote | None
    rejection: PriceRejection | None = None

    @property
    def ok(self) -> bool:
        return self.rejection is None


class PriceService:
    def __init__(self, cache: QuoteCache, pricing: Callable[[], PricingTable]) -> None:
        self.cache = cache
        self.pricing = pricing

    def display(self, group_id: int, symbol: str) -> PricedQuote | None:
        """Group-priced quote for display and for VALUING existing positions (any status, and even if
        the symbol is disabled for new trades). None if unknown or unpriceable."""
        p = self.pricing().get(group_id, symbol)
        q = self.cache.get(symbol)
        if p is None or q is None:
            return None
        try:
            return apply_markup(q, p)
        except ValueError:
            log.exception("cannot price %s for group %s", symbol, group_id)
            return None

    def executable(self, group_id: int, symbol: str, *, closing: bool = False) -> PriceResult:
        """`closing=True` for closes, SL/TP and stop-out: a symbol disabled for the group can't be
        OPENED, but positions already in it must stay closable and protected."""
        p = self.pricing().get(group_id, symbol)
        if p is None:
            return PriceResult(None, PriceRejection.UNKNOWN_SYMBOL)
        if not p.enabled and not closing:
            return PriceResult(None, PriceRejection.SYMBOL_DISABLED)
        q = self.cache.get(symbol)
        age = self.cache.age_ms(symbol)
        if q is None or age is None:
            return PriceResult(None, PriceRejection.NO_PRICE)
        if not self.cache.connected or q.status == QuoteStatus.STALE:
            return PriceResult(None, PriceRejection.PRICE_STALE)
        if q.status == QuoteStatus.SUSPECT:
            return PriceResult(None, PriceRejection.PRICE_SUSPECT)
        if age > p.stale_after_ms:
            return PriceResult(None, PriceRejection.PRICE_STALE)  # cache itself may be frozen
        try:
            return PriceResult(apply_markup(q, p))
        except ValueError:
            log.exception("cannot price %s for group %s", symbol, group_id)
            return PriceResult(None, PriceRejection.PRICING_ERROR)
