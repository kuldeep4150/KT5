"""SL/TP + pending-order trigger worker:  python -m app.engine.worker

Run ONE instance. A second one is harmless but wasteful: every candidate is
re-checked by the engine under the account lock, so nothing executes twice.

Flow: the quote cache notifies on each price/status change; symbols are
conflated (latest only) and processed at most every `min_interval_ms`. For each
group that trades the symbol, the database is asked which OPEN positions have an
SL/TP crossed, and which PLACED orders a trigger crossed, at THAT group's price.
Each candidate then runs in its own transaction through the engine, which
re-evaluates it under lock against the current price. Every second, expired
pending orders are swept.

With `touch=True` (the worker inside the web service) every price received is remembered
until it has been checked, so a stop reached for a moment still closes after the price
has moved back. That compares times with the database's, so both clocks must be right.

The database is the source of truth (no in-memory index to drift). The queries
use ix_positions_open_by_instrument and ix_orders_active_pending.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections import deque
from collections.abc import Awaitable, Callable
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.errors import ApiError
from app.core.heartbeat import beat
from app.core.lifecycle import run_service
from app.engine.service import TradingEngine
from app.market.cache import QuoteCache
from app.market.pricing import PricedQuote, PricingTable, RawQuote, apply_markup
from app.market.quote import QuoteStatus
from app.models import Order, Position, TradingAccount
from app.models.enums import OrderState, OrderType, PositionStatus, Side

log = logging.getLogger(__name__)

SEEN_MAX = 2000  # prices kept per symbol while they wait to be checked (oldest dropped first)


class TriggerWorker:
    def __init__(self, sm: async_sessionmaker, engine: TradingEngine, cache: QuoteCache,
                 pricing: Callable[[], PricingTable], *, min_interval_ms: int = 20,
                 expiry_interval_s: float = 1.0, touch: bool = False) -> None:
        self.sm = sm
        self.engine = engine
        self.pricing = pricing
        self.min_interval = min_interval_ms / 1000
        self.expiry_interval = expiry_interval_s
        self._dirty: set[str] = set()
        self._wake = asyncio.Event()
        self.executed = 0
        self.touch = touch
        self._seen: dict[str, deque[tuple[datetime, RawQuote]]] = {}
        self._failed = False
        cache.add_listener(self._on_quote)

    def _on_quote(self, q: RawQuote) -> None:
        if q.status == QuoteStatus.OK:  # nothing can trigger on a stale/suspect price
            if self.touch:
                self._seen.setdefault(q.symbol, deque(maxlen=SEEN_MAX)).append((self.engine.clock(), q))
            self._dirty.add(q.symbol)
            self._wake.set()

    async def _run(self, fn: Callable[..., Awaitable[Any]], **kw: Any) -> Any:
        async with self.sm() as s:
            try:
                result = await fn(s, **kw)
                await s.commit()
                return result
            except ApiError as exc:  # e.g. pending order rejected for margin: the rejection is kept
                self._failed = True
                if exc.commit:
                    await s.commit()
                else:
                    await s.rollback()
                log.info("trigger %s %s -> %s", fn.__name__, kw, exc.code)
            except Exception:
                self._failed = True
                await s.rollback()
                log.exception("trigger %s %s failed", fn.__name__, getattr(kw, "keys", list)())
        return None

    async def _candidates(self, s: AsyncSession, instrument_id: int, group_id: int, bid: Decimal,
                          ask: Decimal, seen: list[tuple[datetime, PricedQuote]]) -> tuple[list[int], list[int]]:
        bids = [bid, *(q.bid for _, q in seen)]
        asks = [ask, *(q.ask for _, q in seen)]
        stops = (await s.scalars(
            select(Position.ticket).join(TradingAccount, TradingAccount.login == Position.account_login).where(
                Position.instrument_id == instrument_id, Position.status == PositionStatus.OPEN,
                TradingAccount.group_id == group_id,
                or_(and_(Position.side == Side.BUY, or_(Position.sl >= min(bids), Position.tp <= max(bids))),
                    and_(Position.side == Side.SELL, or_(Position.sl <= max(asks), Position.tp >= min(asks))))))).all()
        pendings = (await s.scalars(
            select(Order.ticket).join(TradingAccount, TradingAccount.login == Order.account_login).where(
                Order.instrument_id == instrument_id, Order.state == OrderState.PLACED,
                TradingAccount.group_id == group_id,
                or_(and_(Order.order_type == OrderType.BUY_LIMIT, Order.price_trigger >= min(asks)),
                    and_(Order.order_type == OrderType.SELL_LIMIT, Order.price_trigger <= max(bids)),
                    and_(Order.order_type == OrderType.BUY_STOP, Order.price_trigger <= max(asks)),
                    and_(Order.order_type == OrderType.SELL_STOP, Order.price_trigger >= min(bids))))
            .order_by(Order.ticket))).all()
        return list(stops), list(pendings)

    async def watched(self) -> set[int]:
        """Instruments that have anything a price could trigger. One query for the whole batch, so a
        distant database isn't asked about every symbol that merely ticked."""
        async with self.sm() as s:
            stops = select(Position.instrument_id).where(
                Position.status == PositionStatus.OPEN, or_(Position.sl.is_not(None), Position.tp.is_not(None)))
            pendings = select(Order.instrument_id).where(Order.state == OrderState.PLACED)
            return set((await s.scalars(stops.union(pendings))).all())

    async def process_batch(self, symbols: set[str]) -> None:
        if not symbols:
            return
        waiting = {symbol: len(self._seen.get(symbol, ())) for symbol in symbols}
        watched = await self.watched()
        for symbol in sorted(symbols):
            groups = self.pricing().groups_for(symbol, include_disabled=True)
            if not any(sp.instrument_id in watched for _, sp in groups):
                for _ in range(min(waiting[symbol], len(self._seen.get(symbol, ())))):
                    self._seen[symbol].popleft()  # nothing could have been reached by these
                continue
            try:
                await self.process_symbol(symbol)
            except Exception:
                log.exception("processing %s failed", symbol)

    async def process_symbol(self, symbol: str) -> int:
        """Run every trigger that is crossed for `symbol` right now. Returns how many executed."""
        done = 0
        seen = list(self._seen.pop(symbol, ()))
        unchecked = True  # until every group has been looked at without a failure
        self._failed = False
        try:
            done, unchecked = await self._process(symbol, seen)
        finally:
            if unchecked and seen:  # keep them, ahead of anything newer, for the next pass
                self._seen[symbol] = deque([*seen, *self._seen.get(symbol, ())], maxlen=SEEN_MAX)
        self.executed += done
        return done

    async def _process(self, symbol: str, seen: list[tuple[datetime, RawQuote]]) -> tuple[int, bool]:
        done, unpriced = 0, False
        # include groups where the symbol is disabled: their OPEN positions still need SL/TP
        for gid, sp in self.pricing().groups_for(symbol, include_disabled=True):
            r = self.engine.prices.executable(gid, symbol, closing=True)
            if not r.ok:
                unpriced = True
                continue
            priced = []
            for at, raw in seen:
                with contextlib.suppress(ValueError):  # unpriceable with today's markup
                    priced.append((at, apply_markup(raw, sp)))
            async with self.sm() as s:
                stops, pendings = await self._candidates(s, sp.instrument_id, gid, r.quote.bid, r.quote.ask,
                                                         priced)
            if not sp.enabled:
                pendings = []  # no new positions in a disabled symbol
            for ticket in stops:  # protect existing positions before opening new ones
                if await self._run(self.engine.trigger_stop, position_ticket=ticket, seen=priced) is not None:
                    done += 1
            for ticket in pendings:
                if await self._run(self.engine.trigger_pending, order_ticket=ticket, seen=priced) is not None:
                    done += 1
        return done, unpriced or self._failed

    async def expire(self) -> int:
        """Each order in its own short transaction: one sweep must not hold many accounts' locks
        (which would block trading on all of them) until it finishes."""
        async with self.sm() as s:
            due = await self.engine.due_for_expiry(s)
        n = 0
        for ticket in due:
            if await self._run(self.engine.expire_order, order_ticket=ticket):
                n += 1
        return n

    async def run(self) -> None:
        loop = asyncio.get_running_loop()
        next_expiry = loop.time()
        while True:
            timeout = max(0.0, next_expiry - loop.time())
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._wake.wait(), timeout)
            self._wake.clear()
            batch, self._dirty = self._dirty, set()
            try:
                await self.process_batch(batch)
            except Exception:
                log.exception("trigger pass failed")
                self._dirty |= batch  # try these again
            if loop.time() >= next_expiry:
                await self.expire()
                next_expiry = loop.time() + self.expiry_interval
                beat("trigger")  # the loop is turning and the database answers
            await asyncio.sleep(self.min_interval)


async def main() -> None:
    from redis.asyncio import Redis

    from app.alerts import AlertWorker
    from app.core.config import get_settings
    from app.db.session import SessionLocal, engine
    from app.finance.fx import LiveRates
    from app.market.prices import PriceService
    from app.market.pricing import PricingHolder, load_pricing
    from app.services.account_state import load_fx_pairs

    st = get_settings()
    redis = Redis.from_url(str(st.redis_url), health_check_interval=5, socket_keepalive=True)
    pricing = PricingHolder(await load_pricing(SessionLocal))
    cache = QuoteCache()
    pairs = await load_fx_pairs(SessionLocal)
    trading = TradingEngine(PriceService(cache, pricing), LiveRates(cache.get, pairs),
                            LiveRates(cache.get, pairs, allow_stale=True))
    worker = TriggerWorker(SessionLocal, trading, cache, pricing)
    alerts = AlertWorker(SessionLocal, cache, pricing, trading.clock)
    tasks = [asyncio.create_task(cache.run(redis)),
             asyncio.create_task(cache.expiry_loop(lambda s: pricing().stale_after_ms(s))),
             asyncio.create_task(pricing.refresh_loop(SessionLocal, st.pricing_refresh_s)),
             asyncio.create_task(worker.run()),
             asyncio.create_task(alerts.run())]
    try:
        await asyncio.gather(*tasks)
    finally:
        for t in tasks:
            t.cancel()
        await redis.aclose()
        await engine.dispose()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    run_service(main)
