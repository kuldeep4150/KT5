"""M1 bar aggregation in the gateway (it sees every accepted tick).

Bars are built from RAW bid prices by source time (MT5 convention), kept in
memory and upserted once a second, so the live tick path never waits on the DB.
Higher timeframes are rolled up from M1 at query time (api/market.py).

Upsert rules (safe across gateway restarts mid-minute):
open = kept, high = greatest, low = least, close = latest, tick_volume = greatest.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import func
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.market.quote import Quote
from app.models import Bar
from app.models.enums import Timeframe

log = logging.getLogger(__name__)
_MINUTE_MS = 60_000
_CHUNK = 2000  # 9 parameters per row; asyncpg allows 32767 per statement


@dataclass
class _Open:
    minute_ms: int
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    ticks: int
    spread_points: int
    dirty: bool = True


class BarAggregator:
    def __init__(self, sm: async_sessionmaker, digits: dict[int, int], flush_interval_s: float = 1.0) -> None:
        self.sm = sm
        self.digits = digits  # instrument_id -> digits (spread in points)
        self.interval = flush_interval_s
        self._open: dict[int, _Open] = {}
        self._done: list[tuple[int, _Open]] = []

    def on_quotes(self, quotes: list[Quote]) -> None:
        for q in quotes:
            minute = q.source_ts_ms // _MINUTE_MS * _MINUTE_MS
            spread = int((q.ask - q.bid).scaleb(self.digits.get(q.instrument_id, 5)))
            cur = self._open.get(q.instrument_id)
            if cur is not None and minute < cur.minute_ms:
                continue  # late tick for an already-closed minute: ignore
            if cur is None or minute > cur.minute_ms:
                if cur is not None:
                    self._done.append((q.instrument_id, cur))
                self._open[q.instrument_id] = _Open(minute, q.bid, q.bid, q.bid, q.bid, 1, spread)
                continue
            cur.high = max(cur.high, q.bid)
            cur.low = min(cur.low, q.bid)
            cur.close = q.bid
            cur.ticks += 1
            cur.spread_points = spread
            cur.dirty = True

    def _rows(self) -> list[dict]:
        rows = [(iid, b) for iid, b in self._done]
        rows += [(iid, b) for iid, b in self._open.items() if b.dirty]
        self._done = []
        for _, b in self._open.items():
            b.dirty = False
        return [dict(instrument_id=iid, timeframe=Timeframe.M1,
                     open_time=datetime.fromtimestamp(b.minute_ms / 1000, tz=UTC), open=b.open, high=b.high,
                     low=b.low, close=b.close, tick_volume=b.ticks, spread_points=b.spread_points)
                for iid, b in rows]

    async def flush(self) -> int:
        taken_done, taken_open = self._done, [b for b in self._open.values() if b.dirty]
        rows = self._rows()
        if not rows:
            return 0
        try:
            async with self.sm() as s, s.begin():
                for start in range(0, len(rows), _CHUNK):
                    await s.execute(self._upsert(rows[start:start + _CHUNK]))
        except BaseException:
            # nothing was committed: keep the closed bars (ahead of newer ones) and
            # re-mark the open ones, so the next flush writes them
            self._done = taken_done + self._done
            for b in taken_open:
                b.dirty = True
            raise
        return len(rows)

    @staticmethod
    def _upsert(rows: list[dict]):
        stmt = insert(Bar).values(rows)
        return stmt.on_conflict_do_update(
            index_elements=[Bar.instrument_id, Bar.timeframe, Bar.open_time],
            set_={"high": func.greatest(Bar.high, stmt.excluded.high),
                  "low": func.least(Bar.low, stmt.excluded.low),
                  "close": stmt.excluded.close,
                  "tick_volume": func.greatest(Bar.tick_volume, stmt.excluded.tick_volume),
                  "spread_points": stmt.excluded.spread_points})

    async def run(self) -> None:
        while True:
            await asyncio.sleep(self.interval)
            try:
                await self.flush()
            except Exception:
                log.exception("bar flush failed")
