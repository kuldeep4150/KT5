"""Client pricing: raw feed quote -> per-group quote with spread markup.

The SAME function prices the terminal's display and the engine's fills, so a
client always sees the price they would be filled at.

Markup is applied in whole points so prices stay on the instrument's grid:
    bid -= floor(markup / 2) points,  ask += ceil(markup / 2) points
(an odd markup puts the extra point on the ask). If the result is narrower than
`min_spread_points`, it is widened around the mid the same way. Daily high/low
are bid prices (MT5 convention) and get the bid-side shift.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.market.quote import QuoteStatus
from app.models import AccountGroup, GroupSymbol, Instrument

log = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class SymbolPricing:
    instrument_id: int
    symbol: str
    description: str
    digits: int
    markup_points: int
    min_spread_points: int
    stale_after_ms: int
    enabled: bool = True
    sort_order: int = 0


@dataclass(frozen=True, slots=True)
class RawQuote:
    """What the cache holds (pre-markup)."""

    symbol: str
    bid: Decimal
    ask: Decimal
    high: Decimal | None
    low: Decimal | None
    source_ts_ms: int
    received_ts_ms: int  # last tick OR keepalive
    sequence: int
    status: QuoteStatus


@dataclass(frozen=True, slots=True)
class PricedQuote:
    symbol: str
    bid: Decimal
    ask: Decimal
    high: Decimal | None
    low: Decimal | None
    spread_points: int
    source_ts_ms: int
    received_ts_ms: int
    sequence: int
    status: QuoteStatus

    def to_client(self) -> dict[str, object]:
        return {
            "s": self.symbol, "b": str(self.bid), "a": str(self.ask),
            "h": None if self.high is None else str(self.high),
            "l": None if self.low is None else str(self.low),
            "sp": self.spread_points, "t": self.source_ts_ms, "st": self.status.value,
        }


def _to_points(price: Decimal, digits: int) -> int:
    scaled = price.scaleb(digits)
    if scaled != scaled.to_integral_value():
        raise ValueError(f"price {price} is not on a {digits}-digit grid")
    return int(scaled)


def _from_points(points: int, digits: int) -> Decimal:
    return Decimal(points).scaleb(-digits)


def apply_markup(q: RawQuote, p: SymbolPricing) -> PricedQuote:
    d = p.digits
    bid_pts, ask_pts = _to_points(q.bid, d), _to_points(q.ask, d)
    down = p.markup_points // 2
    up = p.markup_points - down
    bid_pts -= down
    ask_pts += up
    spread = ask_pts - bid_pts
    if spread < p.min_spread_points:
        extra = p.min_spread_points - spread
        bid_pts -= extra // 2
        ask_pts += extra - extra // 2
        down += extra // 2
    if bid_pts <= 0:
        raise ValueError(f"markup {p.markup_points} pushes {p.symbol} bid to {bid_pts} points")

    def shift(v: Decimal | None) -> Decimal | None:
        return None if v is None else _from_points(_to_points(v, d) - down, d)

    return PricedQuote(
        symbol=q.symbol, bid=_from_points(bid_pts, d), ask=_from_points(ask_pts, d),
        high=shift(q.high), low=shift(q.low), spread_points=ask_pts - bid_pts,
        source_ts_ms=q.source_ts_ms, received_ts_ms=q.received_ts_ms, sequence=q.sequence,
        status=q.status,
    )


class PricingTable:
    """Immutable snapshot: group_id -> symbol -> SymbolPricing."""

    def __init__(self, by_group: dict[int, dict[str, SymbolPricing]], group_ids: dict[str, int]) -> None:
        self._by_group = by_group
        self._group_ids = group_ids

    def get(self, group_id: int, symbol: str) -> SymbolPricing | None:
        return self._by_group.get(group_id, {}).get(symbol)

    def symbols(self, group_id: int) -> list[SymbolPricing]:
        """Tradable symbols for a group, in display order."""
        rows = [p for p in self._by_group.get(group_id, {}).values() if p.enabled]
        return sorted(rows, key=lambda p: (p.sort_order, p.symbol))

    def group_id(self, name: str) -> int | None:
        return self._group_ids.get(name)

    def groups_for(self, symbol: str, *, include_disabled: bool = False) -> list[tuple[int, SymbolPricing]]:
        """Groups that can trade `symbol` (or merely HOLD positions in it, with include_disabled)."""
        return [(gid, p) for gid, t in self._by_group.items()
                if (p := t.get(symbol)) is not None and (p.enabled or include_disabled)]

    def stale_after_ms(self, symbol: str) -> int | None:
        """Instrument-level setting (the same in every group)."""
        for table in self._by_group.values():
            p = table.get(symbol)
            if p is not None:
                return p.stale_after_ms
        return None


async def load_pricing(sessionmaker: async_sessionmaker) -> PricingTable:
    async with sessionmaker() as s:
        instruments = (await s.scalars(select(Instrument).where(Instrument.is_active.is_(True)))).all()
        groups = (await s.scalars(select(AccountGroup).where(AccountGroup.is_active.is_(True)))).all()
        overrides = {(o.group_id, o.instrument_id): o for o in (await s.scalars(select(GroupSymbol))).all()}
    by_group: dict[int, dict[str, SymbolPricing]] = {}
    for g in groups:
        table: dict[str, SymbolPricing] = {}
        for i in instruments:
            o = overrides.get((g.id, i.id))
            markup = o.spread_markup_points if o is not None and o.spread_markup_points is not None \
                else i.spread_markup_points
            table[i.symbol] = SymbolPricing(
                instrument_id=i.id, symbol=i.symbol, description=i.description, digits=i.digits,
                markup_points=markup, min_spread_points=i.min_spread_points,
                stale_after_ms=i.stale_after_ms, enabled=o.enabled if o is not None else True,
                sort_order=i.sort_order,
            )
        by_group[g.id] = table
    return PricingTable(by_group, {g.name: g.id for g in groups})


class PricingHolder:
    """Holds the current table; refreshed in the background, swapped atomically."""

    def __init__(self, table: PricingTable) -> None:
        self.table = table

    def __call__(self) -> PricingTable:
        return self.table

    async def refresh_loop(self, sessionmaker: async_sessionmaker, interval_s: int,
                           on_change: Callable[[], None] | None = None) -> None:
        while True:
            await asyncio.sleep(interval_s)
            try:
                self.table = await load_pricing(sessionmaker)
                if on_change:
                    on_change()
            except Exception:  # keep serving the last good table
                log.exception("pricing refresh failed")
