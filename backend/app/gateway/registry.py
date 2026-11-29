"""Instrument lookup by the broker's source symbol."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Iterable
from dataclasses import dataclass
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.models import Instrument

log = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class InstrumentInfo:
    id: int
    symbol: str
    source_symbol: str
    digits: int
    point: Decimal
    tick_size: Decimal
    contract_size: Decimal
    volume_min: Decimal
    volume_max: Decimal
    volume_step: Decimal
    stale_after_ms: int
    max_tick_jump_pct: Decimal = Decimal("1")
    spike_confirm_ticks: int = 3


class InstrumentRegistry:
    """In-memory map, swapped atomically on refresh."""

    def __init__(self, instruments: Iterable[InstrumentInfo] = ()) -> None:
        self._by_source: dict[str, InstrumentInfo] = {}
        self.replace(instruments)

    def replace(self, instruments: Iterable[InstrumentInfo]) -> None:
        self._by_source = {i.source_symbol: i for i in instruments}

    def by_source(self, source_symbol: str) -> InstrumentInfo | None:
        return self._by_source.get(source_symbol)

    def all(self) -> list[InstrumentInfo]:
        return list(self._by_source.values())


async def load_instruments(sessionmaker: async_sessionmaker) -> list[InstrumentInfo]:
    async with sessionmaker() as s:
        rows = (await s.scalars(select(Instrument).where(Instrument.is_active.is_(True)))).all()
    return [
        InstrumentInfo(
            id=r.id, symbol=r.symbol, source_symbol=r.source_symbol, digits=r.digits, point=r.point,
            tick_size=r.tick_size, contract_size=r.contract_size, volume_min=r.volume_min,
            volume_max=r.volume_max, volume_step=r.volume_step, stale_after_ms=r.stale_after_ms,
            max_tick_jump_pct=r.max_tick_jump_pct, spike_confirm_ticks=r.spike_confirm_ticks,
        )
        for r in rows
    ]


async def refresh_loop(
    registry: InstrumentRegistry, sessionmaker: async_sessionmaker, interval_s: int
) -> None:
    while True:
        await asyncio.sleep(interval_s)
        try:
            registry.replace(await load_instruments(sessionmaker))
        except Exception:  # keep serving the last good map
            log.exception("instrument refresh failed")
