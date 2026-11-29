"""End-to-end over real TCP sockets, with in-memory sinks."""

import asyncio
import struct
from decimal import Decimal

import orjson
import pytest

from app.gateway.registry import InstrumentRegistry
from app.gateway.service import GatewayConfig, GatewayService
from app.gateway.stale import StaleMonitor
from app.market.quote import QuoteStatus
from app.models.enums import BridgeEventType
from tests.gateway_fakes import GOOD_KEY, FakeClock, MemoryHealth, MemorySink, MemoryTicks, instrument

SESSION = 1_764_300_000_000


class Bridge:
    """Minimal protocol client."""

    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.r, self.w = reader, writer
        self.seq = SESSION * 1_000_000

    def next(self) -> int:
        self.seq += 1
        return self.seq

    async def send(self, obj: dict) -> None:
        p = orjson.dumps(obj)
        self.w.write(struct.pack(">I", len(p)) + p)
        await self.w.drain()

    async def recv(self, timeout: float = 2) -> dict | None:
        try:
            (n,) = struct.unpack(">I", await asyncio.wait_for(self.r.readexactly(4), timeout))
            return orjson.loads(await self.r.readexactly(n))
        except asyncio.IncompleteReadError:
            return None

    async def hello(self, key: str = GOOD_KEY, source: str = "mt5-feed-1", v: int = 1) -> dict | None:
        await self.send({"type": "hello", "v": v, "source": source, "key": key, "session": SESSION,
                         "symbols": ["EURUSD", "XAUUSD.m", "BTCUSD"]})
        return await self.recv()

    async def ticks(self, *items: list) -> None:
        await self.send({"type": "ticks", "q": [[self.next(), *it] for it in items]})

    async def closed(self, timeout: float = 2) -> bool:
        try:
            while True:
                data = await asyncio.wait_for(self.r.read(4096), timeout)
                if not data:
                    return True
        except (TimeoutError, ConnectionError):
            return False


@pytest.fixture
async def gw():
    clock = FakeClock()
    registry = InstrumentRegistry([instrument(1, "EURUSD", 5),
                                   instrument(2, "XAUUSD", 2, source="XAUUSD.m", contract="100")])
    sink, ticks, health = MemorySink(), MemoryTicks(), MemoryHealth()
    stale = StaleMonitor(registry, sink, health, clock)
    cfg = GatewayConfig(auth_timeout_ms=500, heartbeat_timeout_ms=400, activity_flush_ms=0)
    svc = GatewayService(cfg, registry, sink, ticks, health, stale, clock_ms=clock)
    server = await svc.start("127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]

    async def connect() -> Bridge:
        return Bridge(*await asyncio.open_connection("127.0.0.1", port))

    yield svc, connect, clock, sink, ticks, health, stale
    server.close()
    await server.wait_closed()


async def _settle() -> None:
    await asyncio.sleep(0.05)


async def test_auth_failure_returns_error_and_closes(gw):
    svc, connect, *_ = gw
    b = await connect()
    reply = await b.hello(key="kt5b_wrong_key_000000000000")
    assert reply["type"] == "error" and reply["code"] == "AUTH_FAILED"
    assert await b.closed()
    assert svc.active_sources == []


async def test_unsupported_version(gw):
    _, connect, *_ = gw
    reply = await (await connect()).hello(v=2)
    assert reply["code"] == "UNSUPPORTED_VERSION"


async def test_non_hello_first_frame_rejected(gw):
    _, connect, *_ = gw
    b = await connect()
    await b.send({"type": "hb", "seq": 1, "t": 0})
    assert (await b.recv())["code"] == "BAD_MESSAGE"


async def test_auth_timeout(gw):
    _, connect, *_ = gw
    b = await connect()
    assert (await b.recv())["code"] == "AUTH_TIMEOUT"


async def test_welcome_then_ticks_flow_to_sinks(gw):
    svc, connect, clock, sink, ticks, health, _ = gw
    b = await connect()
    reply = await b.hello()
    assert reply["type"] == "welcome" and reply["timeout_ms"] == 400
    assert health.connects == [1]
    # unknown symbols in hello are reported once
    assert any(e[1] == BridgeEventType.INVALID_TICK and e[3]["symbols"] == ["BTCUSD"] for e in health.events)

    await b.ticks(["EURUSD", "1.08123", "1.08125", "1.08300", "1.07900", clock.now, 0],
                  ["XAUUSD.m", "2650.15", "2650.40", "", "", clock.now - 10, 0])
    await _settle()
    assert [(q.symbol, q.bid, q.ask) for q in sink.quotes] == [
        ("EURUSD", Decimal("1.08123"), Decimal("1.08125")),
        ("XAUUSD", Decimal("2650.15"), Decimal("2650.40")),  # mapped from broker symbol
    ]
    assert len(ticks.rows) == 2 and ticks.rows[0][0] == 1


async def test_invalid_ticks_dropped_and_reported_once(gw):
    _, connect, clock, sink, _, health, _ = gw
    b = await connect()
    await b.hello()
    for _ in range(3):
        await b.ticks(["EURUSD", "1.08130", "1.08120", "", "", clock.now, 0])  # crossed
    await b.ticks(["BTCUSD", "1", "2", "", "", clock.now, 0])
    await b.ticks(["EURUSD", "1.08120", "1.08130", "", "", clock.now - 9000, 0])  # too old
    await _settle()
    assert sink.quotes == []
    reasons = [e[3]["reason"] for e in health.events
               if e[1] == BridgeEventType.INVALID_TICK and "reason" in (e[3] or {}) and "symbol" in e[3]]
    assert reasons == ["CROSSED", "UNKNOWN_SYMBOL", "TOO_OLD"]  # crossed rate-limited to one event


async def test_duplicate_sequence_dropped_and_gap_reported(gw):
    _, connect, clock, sink, _, health, _ = gw
    b = await connect()
    await b.hello()
    await b.send({"type": "ticks", "q": [[10, "EURUSD", "1.1000", "1.1000", "", "", clock.now, 0],
                                         [10, "EURUSD", "1.1002", "1.1002", "", "", clock.now, 0],
                                         [15, "EURUSD", "1.1003", "1.1003", "", "", clock.now, 0]]})
    await _settle()
    assert [q.bid for q in sink.quotes] == [Decimal("1.1000"), Decimal("1.1003")]
    gaps = [e[3] for e in health.events if e[1] == BridgeEventType.SEQUENCE_GAP]
    assert gaps == [{"missing": 4, "resumed_at": 15}]


async def test_unchanged_refresh_is_keepalive_only(gw):
    _, connect, clock, sink, ticks, _, stale = gw
    b = await connect()
    await b.hello()
    await b.ticks(["EURUSD", "1.08123", "1.08125", "", "", clock.now, 0])
    await _settle()
    clock.now += 2500
    await b.ticks(["EURUSD", "1.08123", "1.08125", "", "", clock.now - 2500, 1])  # same price
    await _settle()
    assert len(sink.quotes) == 1 and len(ticks.rows) == 1  # not re-published, not stored
    assert sink.touches == ["EURUSD"]
    clock.now += 1000  # 3.5 s after the real tick, 1 s after the keepalive
    await stale.check_once()
    assert stale.status(1) == QuoteStatus.OK


async def test_refresh_with_new_price_is_a_real_tick(gw):
    """The snapshot after a reconnect is a refresh item, but carries a new price."""
    _, connect, clock, sink, ticks, _, _ = gw
    b = await connect()
    await b.hello()
    await b.ticks(["EURUSD", "1.08123", "1.08125", "", "", clock.now - 60_000, 1])
    await _settle()
    assert [q.bid for q in sink.quotes] == [Decimal("1.08123")]
    assert len(ticks.rows) == 1 and sink.touches == []


async def test_one_address_cannot_take_all_auth_slots(gw):
    svc, connect, *_ = gw
    idle = [await connect(), await connect()]  # per-IP limit is 2; they never say hello
    await _settle()
    third = await connect()
    # closed at once with no error frame -- well before its own 500 ms auth timeout
    assert await third.recv(timeout=0.3) is None
    for b in idle:
        b.w.close()


async def test_spec_mismatch_recorded_not_applied(gw):
    svc, connect, *_, health, _ = gw
    b = await connect()
    await b.hello()
    await b.send({"type": "spec", "seq": b.next(), "spec": {
        "s": "XAUUSD.m", "digits": 2, "point": "0.01", "contract": "1", "tick_size": "0.01",
        "vmin": "0.01", "vmax": "100", "vstep": "0.01"}})
    await _settle()
    specs = [e for e in health.events if e[1] == BridgeEventType.SYMBOL_SPEC]
    assert len(specs) == 1 and set(specs[0][3]["mismatch"]) == {"contract"}
    assert svc.registry.by_source("XAUUSD.m").contract_size == Decimal("100")


async def test_spec_reports_the_contract_size_to_the_sync(gw):
    svc, connect, *_ = gw
    offered = []

    class Sync:
        def offer(self, source_id, instrument_id, value):
            offered.append((source_id, instrument_id, value))

    svc.contracts = Sync()
    b = await connect()
    await b.hello()
    for symbol in ("XAUUSD.m", "BTCUSD"):  # the unknown symbol is not offered
        await b.send({"type": "spec", "seq": b.next(), "spec": {
            "s": symbol, "digits": 2, "point": "0.01", "contract": "10", "tick_size": "0.01",
            "vmin": "0.01", "vmax": "100", "vstep": "0.01"}})
    await _settle()
    assert offered == [(1, 2, Decimal("10"))]


async def test_heartbeat_timeout_disconnects_and_forces_stale(gw):
    svc, connect, clock, sink, _, health, stale = gw
    b = await connect()
    await b.hello()
    await b.ticks(["EURUSD", "1.08123", "1.08125", "", "", clock.now, 0])
    await _settle()
    await stale.check_once()
    assert stale.status(1) == QuoteStatus.OK
    assert await b.closed(timeout=2)  # no frames for 400 ms
    await _settle()
    assert BridgeEventType.HEARTBEAT_TIMEOUT in health.event_types()
    assert health.disconnects and health.disconnects[0][1] == "heartbeat timeout"
    await stale.check_once()
    assert stale.status(1) == QuoteStatus.STALE  # immediately, not after stale_after_ms


async def test_new_connection_replaces_old(gw):
    svc, connect, clock, sink, *_ = gw
    first = await connect()
    await first.hello()
    second = await connect()
    assert (await second.hello())["type"] == "welcome"
    reply = await first.recv()
    assert reply["code"] == "REPLACED"
    assert await first.closed()
    await second.ticks(["EURUSD", "1.08123", "1.08125", "", "", clock.now, 0])
    await _settle()
    assert len(sink.quotes) == 1 and svc.active_sources == [1]


async def test_stale_monitor_transitions(gw):
    _, connect, clock, sink, _, health, stale = gw
    await stale.check_once()  # startup: no data -> everything STALE
    assert set(sink.statuses) == {("EURUSD", QuoteStatus.STALE), ("XAUUSD", QuoteStatus.STALE)}
    b = await connect()
    await b.hello()
    await b.ticks(["EURUSD", "1.08123", "1.08125", "", "", clock.now, 0])
    await _settle()
    await stale.check_once()
    assert sink.statuses[-1] == ("EURUSD", QuoteStatus.OK)
    clock.now += 3001
    await stale.check_once()
    assert sink.statuses[-1] == ("EURUSD", QuoteStatus.STALE)
    assert {BridgeEventType.RECOVERED, BridgeEventType.STALE} <= set(health.event_types())


# ------------------------------------------------------------------ spike filter


async def test_spike_glitch_held_marked_suspect_then_rejected(gw):
    _, connect, clock, sink, ticks, health, stale = gw
    b = await connect()
    await b.hello()
    await b.ticks(["EURUSD", "1.08000", "1.08002", "", "", clock.now, 0])
    await _settle()
    await stale.check_once()
    assert stale.status(1) == QuoteStatus.OK

    await b.ticks(["EURUSD", "0.10800", "0.10802", "", "", clock.now, 0])  # glitch
    await _settle()
    assert [q.bid for q in sink.quotes] == [Decimal("1.08000")]  # not published
    assert len(ticks.rows) == 1  # not stored
    assert stale.status(1) == QuoteStatus.SUSPECT  # immediately, not on the next 250 ms check
    assert sink.statuses[-1] == ("EURUSD", QuoteStatus.SUSPECT)

    await b.ticks(["EURUSD", "1.08010", "1.08012", "", "", clock.now, 0])  # price comes back
    await _settle()
    assert sink.quotes[-1].bid == Decimal("1.08010")
    assert stale.status(1) == QuoteStatus.OK
    types = health.event_types()
    assert BridgeEventType.SPIKE_HELD in types and BridgeEventType.SPIKE_REJECTED in types
    assert BridgeEventType.SPIKE_CONFIRMED not in types


async def test_genuine_jump_confirmed_after_three_ticks(gw):
    _, connect, clock, sink, _, health, stale = gw
    b = await connect()
    await b.hello()
    await b.ticks(["EURUSD", "1.08000", "1.08002", "", "", clock.now, 0])
    await b.ticks(["EURUSD", "1.10000", "1.10002", "", "", clock.now, 0],
                  ["EURUSD", "1.10010", "1.10012", "", "", clock.now, 0])
    await _settle()
    assert stale.status(1) == QuoteStatus.SUSPECT and len(sink.quotes) == 1
    await b.ticks(["EURUSD", "1.10005", "1.10007", "", "", clock.now, 0])  # 3rd confirmation
    await _settle()
    assert sink.quotes[-1].bid == Decimal("1.10005") and len(sink.quotes) == 2
    assert stale.status(1) == QuoteStatus.OK
    assert BridgeEventType.SPIKE_CONFIRMED in health.event_types()


async def test_hold_in_same_batch_is_not_overwritten_by_earlier_ok_publish(gw):
    """A normal tick and a spike in ONE frame: the normal tick's publish (which writes
    status=OK into the hash) must land before SUSPECT, not after it."""
    _, connect, clock, sink, _, _, stale = gw
    b = await connect()
    await b.hello()
    await b.ticks(["EURUSD", "1.08000", "1.08002", "", "", clock.now, 0])
    await _settle()
    sink.status_log.clear()
    await b.ticks(["EURUSD", "1.08010", "1.08012", "", "", clock.now, 0],
                  ["EURUSD", "0.10800", "0.10802", "", "", clock.now, 0])
    await _settle()
    assert sink.status_log == [("EURUSD", QuoteStatus.OK), ("EURUSD", QuoteStatus.SUSPECT)]
    assert stale.status(1) == QuoteStatus.SUSPECT


async def test_stuck_glitch_refreshes_do_not_confirm(gw):
    _, connect, clock, sink, _, _, stale = gw
    b = await connect()
    await b.hello()
    await b.ticks(["EURUSD", "1.08000", "1.08002", "", "", clock.now, 0])
    await b.ticks(["EURUSD", "0.10800", "0.10802", "", "", clock.now, 0])
    for _ in range(5):
        await b.ticks(["EURUSD", "0.10800", "0.10802", "", "", clock.now - 1000, 1])
    await _settle()
    assert len(sink.quotes) == 1 and stale.status(1) == QuoteStatus.SUSPECT
