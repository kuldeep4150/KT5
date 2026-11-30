"""Gateway outputs. Nothing here makes the bridge reader wait for the network: Redis writes
and DB writes are queued and batched, so a distant or slow server cannot make prices fall behind."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Protocol

import orjson
from redis.asyncio import Redis
from sqlalchemy import insert, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.gateway.auth import ip_allowed, verify_api_key
from app.market.quote import (
    KEEPALIVE_CHANNEL,
    STATUS_CHANNEL,
    TICKS_CHANNEL,
    Quote,
    QuoteStatus,
    quote_key,
)
from app.models import BridgeEvent, BridgeSource, Tick
from app.models.enums import BridgeEventType, BridgeStatus

log = logging.getLogger(__name__)


def _dt(ms: int) -> datetime:
    return datetime.fromtimestamp(ms / 1000, tz=UTC)


# ======================================================================
# Interfaces
# ======================================================================
@dataclass(frozen=True, slots=True)
class AuthenticatedSource:
    id: int
    name: str


class QuoteSink(Protocol):
    async def publish(self, quotes: list[Quote]) -> None: ...
    async def touch(self, symbols: list[str], received_ms: int) -> None: ...
    async def set_status(self, symbol: str, status: QuoteStatus, at_ms: int) -> None: ...


class TickStore(Protocol):
    def enqueue(self, source_id: int, quotes: list[Quote]) -> None: ...


class HealthStore(Protocol):
    async def authenticate(self, name: str, key: str, peer_ip: str | None) -> AuthenticatedSource | None: ...
    def connected(self, source_id: int, at_ms: int, terminal: dict[str, Any]) -> None: ...
    def disconnected(self, source_id: int, at_ms: int, reason: str) -> None: ...
    def activity(self, source_id: int, last_seq: int | None, last_tick_ms: int | None,
                 last_hb_ms: int | None) -> None: ...
    def event(self, source_id: int, event_type: BridgeEventType, instrument_id: int | None = None,
              details: dict[str, Any] | None = None) -> None: ...


# ======================================================================
# Redis: latest quote hash + pub/sub
# ======================================================================
class RedisQuoteSink:
    def __init__(self, redis: Redis) -> None:
        self._r = redis
        self._last_error_log = 0.0

    async def publish(self, quotes: list[Quote]) -> None:
        pipe = self._r.pipeline(transaction=False)
        for q in quotes:
            pipe.hset(quote_key(q.symbol), mapping=q.to_redis_hash())
            pipe.publish(TICKS_CHANNEL, q.to_wire())
        await self._run(pipe)

    async def touch(self, symbols: list[str], received_ms: int) -> None:
        """Keepalive for an unchanged quote: refresh `rts` and tell in-process caches,
        but publish no tick (it is not a price change)."""
        pipe = self._r.pipeline(transaction=False)
        for symbol in symbols:
            pipe.hset(quote_key(symbol), mapping={"rts": str(received_ms), "status": QuoteStatus.OK.value})
        pipe.publish(KEEPALIVE_CHANNEL, orjson.dumps({"s": symbols, "r": received_ms}))
        await self._run(pipe)

    async def set_status(self, symbol: str, status: QuoteStatus, at_ms: int) -> None:
        pipe = self._r.pipeline(transaction=False)
        pipe.hset(quote_key(symbol), "status", status.value)
        pipe.publish(STATUS_CHANNEL, orjson.dumps({"s": symbol, "status": status.value, "at": at_ms}))
        await self._run(pipe)

    async def _run(self, pipe: Any) -> None:
        try:
            await pipe.execute()
        except Exception:
            # Redis down => nobody gets prices; executions must treat quotes as stale
            # (they check `rts` age). Keep ingesting; log at most every 5 s.
            now = time.monotonic()
            if now - self._last_error_log > 5:
                self._last_error_log = now
                log.exception("redis publish failed")


class QueuedQuoteSink:
    """Writes to Redis from one background task, in order. Whatever arrived while a round trip
    was in flight goes out together in the next one, so the delay stays near one round trip
    however many frames the bridge sends.

    A price that has waited longer than `max_age_s` (Redis slow or down) is dropped, never
    published late: consumers time quotes by arrival and would take it for a fresh one. Until a
    newer price for that symbol gets through, its keepalives are dropped too."""

    def __init__(self, redis: Redis, *, max_age_s: float = 2.0, timeout_s: float = 5.0,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self._r = redis
        self._max_age = max_age_s
        self._timeout = timeout_s
        self._clock = clock
        self._pending: list[tuple[float, str, Any]] = []
        self._wake = asyncio.Event()
        self._lost: set[str] = set()  # symbols whose newest price never reached Redis
        self._last_error_log = 0.0
        self.dropped = 0

    async def publish(self, quotes: list[Quote]) -> None:
        self._add("tick", list(quotes))

    async def touch(self, symbols: list[str], received_ms: int) -> None:
        self._add("touch", (list(symbols), received_ms))

    async def set_status(self, symbol: str, status: QuoteStatus, at_ms: int) -> None:
        self._add("status", (symbol, status, at_ms))

    def _add(self, kind: str, payload: Any) -> None:
        self._pending.append((self._clock(), kind, payload))
        self._wake.set()

    async def run(self) -> None:
        while True:
            await self._wake.wait()
            await self.flush()

    async def flush(self) -> None:
        items, self._pending = self._pending, []
        self._wake.clear()
        if not items:
            return
        pipe = self._r.pipeline(transaction=False)
        oldest = self._clock() - self._max_age
        sent: set[str] = set()
        lost = set(self._lost)
        for added, kind, payload in items:
            if kind == "tick":
                for q in payload:
                    if added < oldest:
                        lost.add(q.symbol)
                        sent.discard(q.symbol)
                        self.dropped += 1
                        continue
                    lost.discard(q.symbol)
                    sent.add(q.symbol)
                    pipe.hset(quote_key(q.symbol), mapping=q.to_redis_hash())
                    pipe.publish(TICKS_CHANNEL, q.to_wire())
            elif kind == "touch":
                symbols = [s for s in payload[0] if s not in lost]
                if added < oldest or not symbols:
                    continue
                for symbol in symbols:
                    pipe.hset(quote_key(symbol), mapping={"rts": str(payload[1]), "status": QuoteStatus.OK.value})
                pipe.publish(KEEPALIVE_CHANNEL, orjson.dumps({"s": symbols, "r": payload[1]}))
            else:  # a status change is always delivered; an OK for a lost price is not
                symbol, status, at_ms = payload
                if status == QuoteStatus.OK and symbol in lost:
                    continue
                pipe.hset(quote_key(symbol), "status", status.value)
                pipe.publish(STATUS_CHANNEL, orjson.dumps({"s": symbol, "status": status.value, "at": at_ms}))
        if not len(pipe):
            self._lost = lost
            return
        try:
            await asyncio.wait_for(pipe.execute(), self._timeout)
            self._lost = lost
        except Exception:
            self._lost = lost | sent
            now = time.monotonic()
            if now - self._last_error_log > 5:
                self._last_error_log = now
                log.exception("redis publish failed")


# ======================================================================
# Postgres: batched tick persistence
# ======================================================================
class DbTickStore:
    def __init__(self, sessionmaker: async_sessionmaker, *, batch: int, interval_ms: int,
                 queue_max: int) -> None:
        self._sm = sessionmaker
        self._batch = batch
        self._interval = interval_ms / 1000
        self._q: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=queue_max)
        self.dropped = 0

    def enqueue(self, source_id: int, quotes: list[Quote]) -> None:
        for q in quotes:
            try:
                self._q.put_nowait(dict(
                    instrument_id=q.instrument_id, source_id=source_id, sequence=q.sequence,
                    bid=q.bid, ask=q.ask, source_ts=_dt(q.source_ts_ms), received_at=_dt(q.received_ts_ms),
                ))
            except asyncio.QueueFull:
                self.dropped += 1
                if self.dropped % 10_000 == 1:
                    log.error("tick persistence queue full; %d ticks dropped so far", self.dropped)

    async def run(self) -> None:
        while True:
            rows = [await self._q.get()]
            deadline = asyncio.get_running_loop().time() + self._interval
            while len(rows) < self._batch:
                timeout = deadline - asyncio.get_running_loop().time()
                if timeout <= 0:
                    break
                try:
                    rows.append(await asyncio.wait_for(self._q.get(), timeout))
                except TimeoutError:
                    break
            await self._write(rows)

    async def _write(self, rows: list[dict[str, Any]]) -> None:
        for attempt in range(3):
            try:
                async with self._sm() as s, s.begin():
                    await s.execute(insert(Tick), rows)
                return
            except Exception:
                log.exception("tick batch insert failed (attempt %d/3, %d rows)", attempt + 1, len(rows))
                await asyncio.sleep(0.5 * (attempt + 1))
        self.dropped += len(rows)


# ======================================================================
# Postgres: bridge health (auth is direct; writes go through a queue)
# ======================================================================
class DbHealthStore:
    def __init__(self, sessionmaker: async_sessionmaker) -> None:
        self._sm = sessionmaker
        self._q: asyncio.Queue[Callable[[AsyncSession], Awaitable[None]]] = asyncio.Queue(maxsize=10_000)
        self._activity: dict[int, dict[str, Any]] = {}  # not yet written: only the newest matters

    async def authenticate(self, name: str, key: str, peer_ip: str | None) -> AuthenticatedSource | None:
        async with self._sm() as s:
            src = await s.scalar(select(BridgeSource).where(BridgeSource.name == name))
        if src is None:
            return None
        if not verify_api_key(key, src.api_key_hash) or not ip_allowed(peer_ip, src.allowed_cidr):
            self.event(src.id, BridgeEventType.AUTH_FAILED, details={"peer": peer_ip})
            return None
        return AuthenticatedSource(id=src.id, name=src.name)

    def connected(self, source_id: int, at_ms: int, terminal: dict[str, Any]) -> None:
        async def op(s: AsyncSession) -> None:
            await s.execute(update(BridgeSource).where(BridgeSource.id == source_id).values(
                status=BridgeStatus.CONNECTED, connected_at=_dt(at_ms), last_heartbeat_at=_dt(at_ms),
                terminal_info=terminal))
        self._submit(op)
        self.event(source_id, BridgeEventType.CONNECT, details={"terminal": terminal})

    def disconnected(self, source_id: int, at_ms: int, reason: str) -> None:
        async def op(s: AsyncSession) -> None:
            await s.execute(update(BridgeSource).where(BridgeSource.id == source_id).values(
                status=BridgeStatus.DISCONNECTED))
        self._submit(op)
        self.event(source_id, BridgeEventType.DISCONNECT, details={"reason": reason})

    def activity(self, source_id: int, last_seq: int | None, last_tick_ms: int | None,
                 last_hb_ms: int | None) -> None:
        values: dict[str, Any] = {}
        if last_seq is not None:
            values["last_sequence"] = last_seq
        if last_tick_ms is not None:
            values["last_tick_at"] = _dt(last_tick_ms)
        if last_hb_ms is not None:
            values["last_heartbeat_at"] = _dt(last_hb_ms)
        if not values:
            return
        waiting = self._activity.get(source_id)
        if waiting is not None:
            waiting.update(values)  # the queued write picks these up
            return
        self._activity[source_id] = values

        async def op(s: AsyncSession) -> None:
            latest = dict(self._activity.get(source_id, values))
            self._activity.pop(source_id, None)
            await s.execute(update(BridgeSource).where(BridgeSource.id == source_id).values(**latest))
        if not self._submit(op):
            del self._activity[source_id]

    def event(self, source_id: int, event_type: BridgeEventType, instrument_id: int | None = None,
              details: dict[str, Any] | None = None) -> None:
        async def op(s: AsyncSession) -> None:
            await s.execute(insert(BridgeEvent).values(
                source_id=source_id, event_type=event_type, instrument_id=instrument_id, details=details))
        self._submit(op)

    def _submit(self, op: Callable[[AsyncSession], Awaitable[None]]) -> bool:
        try:
            self._q.put_nowait(op)
            return True
        except asyncio.QueueFull:
            log.error("bridge health queue full; dropping write")
            return False

    async def run(self) -> None:
        while True:
            ops = [await self._q.get()]
            while len(ops) < 200 and not self._q.empty():
                ops.append(self._q.get_nowait())
            await self._write(ops)

    async def _write(self, ops: list[Callable[[AsyncSession], Awaitable[None]]]) -> None:
        """One transaction for everything waiting; if it fails, one each so a bad write loses only itself."""
        if len(ops) > 1:
            kept = {k: dict(v) for k, v in self._activity.items()}
            try:
                async with self._sm() as s, s.begin():
                    for op in ops:
                        await op(s)
                return
            except Exception:
                log.exception("bridge health batch failed; writing one at a time")
                for key, values in kept.items():
                    self._activity.setdefault(key, values)
        for op in ops:
            try:
                async with self._sm() as s, s.begin():
                    await op(s)
            except Exception:
                log.exception("bridge health write failed")

    async def drain(self, timeout: float = 5.0) -> None:
        """Flush queued writes on shutdown."""
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(timeout):
                while not self._q.empty():
                    op = self._q.get_nowait()
                    async with self._sm() as s, s.begin():
                        await op(s)
