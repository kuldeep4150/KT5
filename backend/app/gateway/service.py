"""TCP server handling bridge connections (docs/bridge-protocol.md)."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import ssl
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from decimal import Decimal

from app.gateway.bars import BarAggregator
from app.gateway.contracts import ContractSizeSync
from app.gateway.protocol import (
    PROTOCOL_VERSION,
    Heartbeat,
    Hello,
    ProtocolError,
    Spec,
    TickItem,
    Ticks,
    encode_frame,
    error_frame,
    parse_message,
    read_frame,
)
from app.gateway.registry import InstrumentInfo, InstrumentRegistry
from app.gateway.sinks import AuthenticatedSource, HealthStore, QuoteSink, TickStore
from app.gateway.spike import SpikeDecision, SpikeFilter, SpikeVerdict
from app.gateway.stale import StaleMonitor
from app.gateway.validator import SequenceGuard, TickReject, ValidationConfig, validate_tick
from app.market.quote import Quote
from app.models.enums import BridgeEventType

log = logging.getLogger(__name__)


def wall_clock_ms() -> int:
    return time.time_ns() // 1_000_000


@dataclass(frozen=True, slots=True)
class GatewayConfig:
    max_frame_bytes: int = 65536
    auth_timeout_ms: int = 5000
    max_pending_auth: int = 16
    max_pending_auth_per_ip: int = 2
    heartbeat_ms: int = 1000
    heartbeat_timeout_ms: int = 5000
    activity_flush_ms: int = 1000
    invalid_event_interval_ms: int = 60_000
    spike_hold_max_ms: int = 5000
    validation: ValidationConfig = field(default_factory=ValidationConfig)


class _Close(Exception):
    """Close the connection, optionally telling the bridge why."""

    def __init__(self, code: str | None, message: str, event: BridgeEventType | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.event = event


@dataclass
class _Conn:
    source: AuthenticatedSource
    writer: asyncio.StreamWriter
    peer: str | None
    seq: SequenceGuard = field(default_factory=SequenceGuard)
    last_tick_ms: int | None = None
    last_hb_ms: int | None = None
    last_flush_ms: int = 0
    replaced: bool = False
    accepted: int = 0
    rejected: dict[str, int] = field(default_factory=dict)


class GatewayService:
    def __init__(self, cfg: GatewayConfig, registry: InstrumentRegistry, sink: QuoteSink,
                 ticks: TickStore, health: HealthStore, stale: StaleMonitor,
                 clock_ms: Callable[[], int] = wall_clock_ms, spike: SpikeFilter | None = None,
                 bars: BarAggregator | None = None, contracts: ContractSizeSync | None = None) -> None:
        self.cfg = cfg
        self.registry = registry
        self.sink = sink
        self.ticks = ticks
        self.health = health
        self.stale = stale
        self.clock = clock_ms
        self.spike = spike or SpikeFilter(cfg.spike_hold_max_ms)
        self.bars = bars
        self.contracts = contracts
        self._active: dict[int, _Conn] = {}
        self._auth_slots = asyncio.Semaphore(cfg.max_pending_auth)
        self._event_last: dict[tuple[int, str, str], int] = {}
        self._last_px: dict[int, tuple[Decimal, Decimal]] = {}  # instrument_id -> last published
        self._pending_by_ip: dict[str | None, int] = {}
        self._handlers: dict[asyncio.Task, asyncio.StreamWriter] = {}  # every open connection

    # ------------------------------------------------------------ server
    async def start(self, host: str, port: int, ssl_ctx: ssl.SSLContext | None = None) -> asyncio.Server:
        server = await asyncio.start_server(self.handle, host, port, ssl=ssl_ctx,
                                            limit=self.cfg.max_frame_bytes + 1024)
        log.info("gateway listening on %s", ", ".join(str(s.getsockname()) for s in server.sockets))
        return server

    async def serve(self, server: asyncio.Server, *, close_timeout_s: float = 5.0) -> None:
        """Serve until cancelled, then drop every connection and return once each has been
        recorded as closed. (Python 3.12 would otherwise wait for bridges to hang up.)"""
        try:
            await asyncio.get_running_loop().create_future()  # `start` is already accepting
        finally:
            server.close()
            handlers = dict(self._handlers)
            for writer in handlers.values():
                writer.transport.abort()  # a polite close can hang on a half-dead peer
            if handlers:
                await asyncio.wait(handlers, timeout=close_timeout_s)
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(server.wait_closed(), close_timeout_s)

    @property
    def active_sources(self) -> list[int]:
        return list(self._active)

    async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        peername = writer.get_extra_info("peername")
        peer = peername[0] if peername else None
        conn: _Conn | None = None
        reason = "closed"
        task = asyncio.current_task()
        assert task is not None
        self._handlers[task] = writer
        task.add_done_callback(lambda t: self._handlers.pop(t, None))
        try:
            conn = await self._handshake(reader, writer, peer)
            await self._serve(reader, conn)
        except _Close as c:
            reason = c.message
            if c.code:
                with contextlib.suppress(Exception):
                    writer.write(error_frame(c.code, c.message))
                    await writer.drain()
            if conn and c.event:
                self.health.event(conn.source.id, c.event, details={"reason": c.message})
        except ProtocolError as e:
            reason = str(e)
            with contextlib.suppress(Exception):
                writer.write(error_frame(e.code, e.message))
                await writer.drain()
        except (asyncio.IncompleteReadError, ConnectionError):
            reason = "connection closed by peer"
        except Exception:
            reason = "internal error"
            log.exception("bridge connection from %s failed", peer)
        finally:
            with contextlib.suppress(Exception):
                writer.close()
                await writer.wait_closed()
            if conn is not None:
                self._on_closed(conn, reason)
            else:
                log.info("connection from %s closed before auth: %s", peer, reason)

    # ------------------------------------------------------------ handshake
    async def _handshake(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter,
                         peer: str | None) -> _Conn:
        # One host must not be able to hold every pre-auth slot (each lasts up to
        # auth_timeout) and so lock the real bridge out.
        if self._pending_by_ip.get(peer, 0) >= self.cfg.max_pending_auth_per_ip:
            raise _Close(None, "too many pending connections from this address")
        if self._auth_slots.locked():
            raise _Close(None, "too many pending connections")
        self._pending_by_ip[peer] = self._pending_by_ip.get(peer, 0) + 1
        try:
            return await self._authenticate(reader, writer, peer)
        finally:
            left = self._pending_by_ip[peer] - 1
            if left:
                self._pending_by_ip[peer] = left
            else:
                del self._pending_by_ip[peer]

    async def _authenticate(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter,
                            peer: str | None) -> _Conn:
        async with self._auth_slots:
            try:
                obj = await asyncio.wait_for(read_frame(reader, self.cfg.max_frame_bytes),
                                             self.cfg.auth_timeout_ms / 1000)
            except TimeoutError:
                raise _Close("AUTH_TIMEOUT", "no hello received") from None
            msg = parse_message(obj)
            if not isinstance(msg, Hello):
                raise _Close("BAD_MESSAGE", "first frame must be hello")
            if msg.v != PROTOCOL_VERSION:
                raise _Close("UNSUPPORTED_VERSION", f"protocol v{msg.v} not supported")
            source = await self.health.authenticate(msg.source, msg.key, peer)
            if source is None:
                await asyncio.sleep(0.5)  # slow down guessing
                raise _Close("AUTH_FAILED", "unknown source or bad key")

        old = self._active.get(source.id)
        if old is not None:  # newest connection wins: the old one may be half-dead
            old.replaced = True
            with contextlib.suppress(Exception):
                old.writer.write(error_frame("REPLACED", "a newer connection for this source arrived"))
                old.writer.close()

        conn = _Conn(source=source, writer=writer, peer=peer)
        self._active[source.id] = conn
        self.stale.source_id = source.id
        now = self.clock()
        writer.write(encode_frame({
            "type": "welcome", "v": PROTOCOL_VERSION, "server_time": now,
            "hb_ms": self.cfg.heartbeat_ms, "timeout_ms": self.cfg.heartbeat_timeout_ms,
        }))
        await writer.drain()
        self.health.connected(source.id, now, {**msg.terminal, "session": msg.session,
                                               "tz_offset_s": msg.tz_offset_s, "peer": peer,
                                               "symbols": msg.symbols})
        unknown = [s for s in msg.symbols if self.registry.by_source(s) is None]
        if unknown:
            self.health.event(source.id, BridgeEventType.INVALID_TICK,
                              details={"reason": TickReject.UNKNOWN_SYMBOL.value, "symbols": unknown})
        log.info("bridge %s connected from %s (session %s)", source.name, peer, msg.session)
        return conn

    # ------------------------------------------------------------ streaming
    async def _serve(self, reader: asyncio.StreamReader, conn: _Conn) -> None:
        timeout = self.cfg.heartbeat_timeout_ms / 1000
        while not conn.replaced:
            try:
                obj = await asyncio.wait_for(read_frame(reader, self.cfg.max_frame_bytes), timeout)
            except TimeoutError:
                raise _Close(None, "heartbeat timeout", BridgeEventType.HEARTBEAT_TIMEOUT) from None
            msg = parse_message(obj)
            if isinstance(msg, Ticks):
                await self._on_ticks(conn, msg)
            elif isinstance(msg, Heartbeat):
                if self._seq_ok(conn, msg.seq):
                    conn.last_hb_ms = self.clock()
            elif isinstance(msg, Spec):
                if self._seq_ok(conn, msg.seq):
                    self._on_spec(conn, msg)
            else:
                raise _Close("BAD_MESSAGE", "unexpected hello")
            self._maybe_flush_activity(conn)

    def _seq_ok(self, conn: _Conn, seq: int) -> bool:
        res = conn.seq.observe(seq)
        if not res.accepted:
            self._count_reject(conn, TickReject.DUPLICATE_SEQ.value)
            return False
        if res.gap:
            self.health.event(conn.source.id, BridgeEventType.SEQUENCE_GAP,
                              details={"missing": res.gap, "resumed_at": seq})
        return True

    async def _on_ticks(self, conn: _Conn, msg: Ticks) -> None:
        now = self.clock()
        quotes: list[Quote] = []
        keepalive: list[str] = []
        released: list[InstrumentInfo] = []
        for item in msg.q:
            if not self._seq_ok(conn, item.seq):
                continue
            inst = self.registry.by_source(item.symbol)
            if inst is None:
                self._reject(conn, None, item.symbol, TickReject.UNKNOWN_SYMBOL, now)
                continue
            reason = validate_tick(item, inst, now, self.cfg.validation)
            if reason is not None:
                self._reject(conn, inst, item.symbol, reason, now, item.bid, item.ask, item.ts)
                continue
            conn.last_tick_ms = now  # the feed is alive, whatever the filter decides

            d = self.spike.check(inst, item.bid, item.ask, refresh=item.refresh, now_ms=now)
            if d.rejected_level is not None:
                self._spike_event(conn, inst, BridgeEventType.SPIKE_REJECTED, d, item,
                                  level=d.rejected_level)
            if d.verdict == SpikeVerdict.HOLD:
                if d.hold_started:
                    self._spike_event(conn, inst, BridgeEventType.SPIKE_HELD, d, item)
                    # publish what this batch already accepted FIRST: every publish writes
                    # status=OK into the quote hash and would overwrite SUSPECT
                    await self._flush(conn, quotes, keepalive, now)
                    self.stale.set_held(inst.id, True)
                    await self.stale.check_instrument(inst)
                continue  # held: not published, not stored, not counted as a live tick
            if d.verdict == SpikeVerdict.CONFIRMED:
                self._spike_event(conn, inst, BridgeEventType.SPIKE_CONFIRMED, d, item)
            if d.released:
                self.stale.set_held(inst.id, False)
                released.append(inst)

            self.stale.mark_tick(inst.id, now)
            px = (item.bid, item.ask)
            if item.refresh and self._last_px.get(inst.id) == px:
                # unchanged re-send: liveness only. Not a tick, so it must not reach
                # chart/tick subscribers or tick storage (would inflate tick volume).
                keepalive.append(inst.symbol)
                continue
            # A refresh whose price differs (e.g. the snapshot after a reconnect) is a
            # genuine new price and is published and stored like any tick.
            self._last_px[inst.id] = px
            quotes.append(Quote(
                instrument_id=inst.id, symbol=inst.symbol, bid=item.bid, ask=item.ask,
                high=item.high, low=item.low, source_ts_ms=item.ts, received_ts_ms=now,
                sequence=item.seq,
            ))
        await self._flush(conn, quotes, keepalive, now)
        for inst in released:  # SUSPECT -> OK only after the confirming price is out
            await self.stale.check_instrument(inst)

    async def _flush(self, conn: _Conn, quotes: list[Quote], keepalive: list[str], now: int) -> None:
        if quotes:
            await self.sink.publish(quotes)
            self.ticks.enqueue(conn.source.id, quotes)
            if self.bars is not None:
                self.bars.on_quotes(quotes)
            conn.accepted += len(quotes)
            quotes.clear()
        if keepalive:
            await self.sink.touch(keepalive, now)
            keepalive.clear()

    def _spike_event(self, conn: _Conn, inst: InstrumentInfo, event: BridgeEventType, d: SpikeDecision,
                     item: TickItem, level: Decimal | None = None) -> None:
        details = {"symbol": inst.symbol, "reference_mid": str(d.reference),
                   "jump_pct": str(round(d.jump_pct, 4)), "bid": str(item.bid),
                   "ask": str(item.ask), "seq": item.seq,
                   "threshold_pct": str(inst.max_tick_jump_pct)}
        if level is not None:
            details["rejected_mid"] = str(level)
        self.health.event(conn.source.id, event, instrument_id=inst.id, details=details)
        log.warning("%s %s: %s", event.value, inst.symbol, details)

    def _reject(self, conn: _Conn, inst: InstrumentInfo | None, symbol: str, reason: TickReject,
                now: int, *values: object) -> None:
        self._count_reject(conn, reason.value)
        key = (conn.source.id, symbol, reason.value)
        if now - self._event_last.get(key, -10**15) < self.cfg.invalid_event_interval_ms:
            return
        self._event_last[key] = now
        self.health.event(conn.source.id, BridgeEventType.INVALID_TICK,
                          instrument_id=inst.id if inst else None,
                          details={"symbol": symbol, "reason": reason.value,
                                   "values": [str(v) for v in values]})
        log.warning("rejected tick %s from %s: %s %s", symbol, conn.source.name, reason.value, values)

    @staticmethod
    def _count_reject(conn: _Conn, reason: str) -> None:
        conn.rejected[reason] = conn.rejected.get(reason, 0) + 1

    def _on_spec(self, conn: _Conn, msg: Spec) -> None:
        spec = msg.spec
        inst = self.registry.by_source(spec.s)
        if inst is None:
            return
        if self.contracts is not None:  # the one thing taken from the feed: how big a lot is
            self.contracts.offer(conn.source.id, inst.id, spec.contract)
        expected = {"digits": inst.digits, "point": inst.point, "contract": inst.contract_size,
                    "tick_size": inst.tick_size, "vmin": inst.volume_min, "vmax": inst.volume_max,
                    "vstep": inst.volume_step}
        diff = {k: {"kt5": str(v), "feed": str(getattr(spec, k))}
                for k, v in expected.items() if getattr(spec, k) != v}
        if diff:
            # contract size follows the feed (ContractSizeSync); everything else only changes via admin
            self.health.event(conn.source.id, BridgeEventType.SYMBOL_SPEC, instrument_id=inst.id,
                              details={"symbol": inst.symbol, "mismatch": diff})
            log.warning("spec mismatch for %s: %s", inst.symbol, diff)

    def _maybe_flush_activity(self, conn: _Conn) -> None:
        now = self.clock()
        if now - conn.last_flush_ms < self.cfg.activity_flush_ms:
            return
        conn.last_flush_ms = now
        self.health.activity(conn.source.id, conn.seq.last, conn.last_tick_ms, conn.last_hb_ms)

    def _on_closed(self, conn: _Conn, reason: str) -> None:
        if conn.replaced:
            reason = "replaced by newer connection"
        if self._active.get(conn.source.id) is conn:
            del self._active[conn.source.id]
            self.health.activity(conn.source.id, conn.seq.last, conn.last_tick_ms, conn.last_hb_ms)
            self.health.disconnected(conn.source.id, self.clock(), reason)
            if not self._active:
                self.stale.force_stale_all()
        log.info("bridge %s disconnected: %s (accepted=%d rejected=%s)", conn.source.name, reason,
                 conn.accepted, conn.rejected)
