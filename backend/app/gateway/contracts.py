"""The size of one lot follows the MT5 feed: `instruments.contract_size` is updated from the
bridge's symbol specifications (a group's lot multiplier then applies, so a cent lot stays
0.01 of it). Nothing else in an instrument is taken from the feed.

A position's value is `lots x contract size`, so the size NEVER changes while the symbol has
an open position or pending order: the change waits and is retried (the bridge only sends
specifications when it connects).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.gateway.registry import InstrumentRegistry, load_instruments
from app.models import BridgeEvent, Instrument, Order, Position
from app.models.enums import ActorType, BridgeEventType, OrderState, PositionStatus
from app.services.audit import audit

log = logging.getLogger(__name__)

MAX_CONTRACT_SIZE = Decimal("10000000")  # beyond any real contract: a broken feed
_STEP = Decimal("0.00000001")  # the column's precision


def plausible(value: Decimal) -> bool:
    return value.is_finite() and 0 < value <= MAX_CONTRACT_SIZE and value == value.quantize(_STEP)


class ContractSizeSync:
    def __init__(self, sessionmaker: async_sessionmaker, registry: InstrumentRegistry,
                 *, retry_s: float = 5.0) -> None:
        self._sm = sessionmaker
        self._registry = registry
        self._retry = retry_s
        self._wake = asyncio.Event()
        self._waiting: set[tuple[int, Decimal]] = set()  # logged once, not on every retry
        self.pending: dict[int, tuple[int, Decimal]] = {}  # instrument id -> (source id, feed size)

    def offer(self, source_id: int, instrument_id: int, value: Decimal) -> None:
        """The latest size a feed reported. Never blocks the price stream."""
        if not plausible(value):
            log.error("ignoring implausible contract size %s for instrument %s", value, instrument_id)
            return
        self.pending[instrument_id] = (source_id, value)
        self._wake.set()

    async def apply_pending(self) -> int:
        """Apply what can be applied now. Returns how many instruments changed."""
        changed = 0
        for instrument_id, offered in list(self.pending.items()):
            try:
                done, applied = await self._apply(instrument_id, *offered)
            except Exception:
                log.exception("could not apply contract size to instrument %s", instrument_id)
                continue
            if done and self.pending.get(instrument_id) == offered:  # not replaced meanwhile
                del self.pending[instrument_id]
            changed += applied
        if changed:
            self._registry.replace(await load_instruments(self._sm))
        return changed

    async def _apply(self, instrument_id: int, source_id: int, value: Decimal) -> tuple[bool, bool]:
        """(nothing left to do, changed)."""
        async with self._sm() as s, s.begin():
            current = await s.scalar(select(Instrument.contract_size).where(Instrument.id == instrument_id))
            if current is None or current == value:
                return True, False
            # FOR UPDATE waits for orders in flight (they hold a key-share lock on the symbol),
            # and the counts below then see what they committed.
            inst = await s.scalar(select(Instrument).where(Instrument.id == instrument_id).with_for_update())
            held = await s.scalar(select(func.count()).select_from(Position).where(
                Position.instrument_id == instrument_id, Position.status == PositionStatus.OPEN))
            pending = await s.scalar(select(func.count()).select_from(Order).where(
                Order.instrument_id == instrument_id, Order.state == OrderState.PLACED))
            if held or pending:
                if (instrument_id, value) not in self._waiting:
                    self._waiting.add((instrument_id, value))
                    log.warning("%s: feed contract size %s waits (KT5 uses %s): %s open positions, %s pending orders",
                                inst.symbol, value, inst.contract_size, held, pending)
                return False, False
            before, symbol = inst.contract_size, inst.symbol
            inst.contract_size = value
            change = {"contract_size": str(value), "source_id": source_id}
            audit(s, actor_type=ActorType.SYSTEM, actor_user_id=None, action="instrument.contract_size_from_feed",
                  entity_type="instrument", entity_id=symbol, before={"contract_size": str(before)}, after=change)
            s.add(BridgeEvent(source_id=source_id, event_type=BridgeEventType.SYMBOL_SPEC,
                              instrument_id=instrument_id,
                              details={"symbol": symbol, "contract_size_applied": str(value), "was": str(before)}))
        self._waiting = {w for w in self._waiting if w[0] != instrument_id}
        log.warning("%s: contract size changed %s -> %s (from the feed)", symbol, before, value)
        return True, True

    async def run(self) -> None:
        while True:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._wake.wait(), self._retry)
            self._wake.clear()
            try:
                await self.apply_pending()
            except Exception:
                log.exception("contract size sync failed")
