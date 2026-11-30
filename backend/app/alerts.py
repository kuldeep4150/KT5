"""Watches prices for the clients' price alerts. It only marks alerts as reached.

Like the trigger worker inside the web service, every price is remembered until it has been
checked, so a price touched for a moment still counts. The database is asked at most once per
`interval_s`, and only when new prices have arrived.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections import deque
from collections.abc import Callable
from datetime import datetime, timedelta
from decimal import Decimal

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.market.cache import QuoteCache
from app.market.pricing import PricingTable, RawQuote, apply_markup
from app.market.quote import QuoteStatus
from app.models import PriceAlert
from app.models.enums import AlertDirection, AlertStatus

log = logging.getLogger(__name__)

SEEN_MAX = 2000  # prices kept per symbol between two checks
SEEN_MARGIN = timedelta(seconds=1)  # a price from before the alert was made must never count


class AlertWorker:
    def __init__(self, sm: async_sessionmaker, cache: QuoteCache, pricing: Callable[[], PricingTable],
                 clock: Callable[[], datetime], *, interval_s: float = 1.0) -> None:
        self.sm = sm
        self.pricing = pricing
        self.clock = clock
        self.interval = interval_s
        self._seen: dict[str, deque[tuple[datetime, RawQuote]]] = {}
        cache.add_listener(self._on_quote)

    def _on_quote(self, q: RawQuote) -> None:
        if q.status == QuoteStatus.OK:  # a stale or suspect price reaches nothing
            self._seen.setdefault(q.symbol, deque(maxlen=SEEN_MAX)).append((self.clock(), q))

    async def check(self) -> int:
        """Mark every active alert that a price seen since the last check has reached."""
        seen, self._seen = self._seen, {}
        if not seen:
            return 0
        try:
            return await self._check(seen)
        except BaseException:
            for symbol, old in seen.items():  # keep them, ahead of anything newer, for the next pass
                self._seen[symbol] = deque([*old, *self._seen.get(symbol, ())], maxlen=SEEN_MAX)
            raise

    async def _check(self, seen: dict[str, deque[tuple[datetime, RawQuote]]]) -> int:
        table = self.pricing()
        done = 0
        async with self.sm() as s, s.begin():
            alerts = (await s.scalars(select(PriceAlert).where(PriceAlert.status == AlertStatus.ACTIVE))).all()
            if not alerts:
                return 0
            symbols = {(gid, sp.instrument_id): sp for symbol in seen
                       for gid, sp in table.groups_for(symbol, include_disabled=True)}
            for a in alerts:
                sp = symbols.get((a.group_id, a.instrument_id))
                if sp is None:
                    continue
                bid = self._reached(a, sp, seen[sp.symbol])
                if bid is None:
                    continue
                # the status condition makes a second worker, or a delete meanwhile, harmless
                result = await s.execute(
                    update(PriceAlert).where(PriceAlert.id == a.id, PriceAlert.status == AlertStatus.ACTIVE)
                    .values(status=AlertStatus.TRIGGERED, triggered_at=self.clock(), triggered_price=bid)
                    .execution_options(synchronize_session=False))
                done += result.rowcount
        return done

    @staticmethod
    def _reached(a: PriceAlert, sp, quotes) -> Decimal | None:
        since = a.created_at + SEEN_MARGIN
        for at, raw in quotes:
            if at <= since:
                continue
            with contextlib.suppress(ValueError):  # unpriceable with today's markup
                bid = apply_markup(raw, sp).bid
                if (bid >= a.price) if a.direction == AlertDirection.ABOVE else (bid <= a.price):
                    return bid
        return None

    async def run(self) -> None:
        while True:
            try:
                await self.check()
            except Exception:
                log.exception("checking price alerts failed")
            await asyncio.sleep(self.interval)
