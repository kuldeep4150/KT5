"""Quote status per instrument, with priority STALE > SUSPECT > OK.

* STALE:   no accepted tick for `stale_after_ms` (default 3000), or the feed is gone.
* SUSPECT: the spike filter is holding a price jump (see spike.py).
* OK:      tradable.

Execution must trade only on OK (and re-check quote age itself)."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable

from app.gateway.registry import InstrumentInfo, InstrumentRegistry
from app.gateway.sinks import HealthStore, QuoteSink
from app.market.quote import QuoteStatus
from app.models.enums import BridgeEventType

log = logging.getLogger(__name__)


class StaleMonitor:
    def __init__(self, registry: InstrumentRegistry, sink: QuoteSink, health: HealthStore,
                 clock_ms: Callable[[], int], interval_ms: int = 250) -> None:
        self._registry = registry
        self._sink = sink
        self._health = health
        self._clock = clock_ms
        self._interval = interval_ms / 1000
        self._last_tick: dict[int, int] = {}  # instrument_id -> received ms
        self._held: set[int] = set()  # instruments with a spike on hold
        self._status: dict[int, QuoteStatus] = {}  # unknown at start => goes STALE on first check
        self.source_id: int | None = None  # current feed, for event attribution

    def status(self, instrument_id: int) -> QuoteStatus | None:
        return self._status.get(instrument_id)

    def mark_tick(self, instrument_id: int, received_ms: int) -> None:
        self._last_tick[instrument_id] = received_ms

    def set_held(self, instrument_id: int, held: bool) -> None:
        if held:
            self._held.add(instrument_id)
        else:
            self._held.discard(instrument_id)

    def force_stale_all(self) -> None:
        """Feed lost: every quote is stale right now, not in 3 s."""
        self._last_tick.clear()

    def _compute(self, inst: InstrumentInfo, now: int) -> QuoteStatus:
        last = self._last_tick.get(inst.id)
        if last is None or now - last > inst.stale_after_ms:
            return QuoteStatus.STALE
        if inst.id in self._held:
            return QuoteStatus.SUSPECT
        return QuoteStatus.OK

    async def check_instrument(self, inst: InstrumentInfo) -> None:
        """Re-evaluate one instrument now (used when a spike hold starts/ends)."""
        await self._apply(inst, self._clock())

    async def check_once(self) -> None:
        now = self._clock()
        for inst in self._registry.all():
            await self._apply(inst, now)

    async def _apply(self, inst: InstrumentInfo, now: int) -> None:
        new = self._compute(inst, now)
        old = self._status.get(inst.id)
        if new == old:
            return
        self._status[inst.id] = new
        await self._sink.set_status(inst.symbol, new, now)
        if old is not None and self.source_id is not None:
            event = None
            if new == QuoteStatus.STALE:
                event = BridgeEventType.STALE
            elif old == QuoteStatus.STALE:
                event = BridgeEventType.RECOVERED
            if event is not None:  # SUSPECT <-> OK is covered by the SPIKE_* events
                self._health.event(self.source_id, event, instrument_id=inst.id,
                                   details={"last_tick_ms": self._last_tick.get(inst.id), "at": now})
        log.log(logging.INFO if new == QuoteStatus.OK else logging.WARNING,
                "%s is %s", inst.symbol, new.value)

    async def run(self) -> None:
        while True:
            try:
                await self.check_once()
            except Exception:
                log.exception("stale check failed")
            await asyncio.sleep(self._interval)
