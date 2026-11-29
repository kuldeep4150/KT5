import asyncio
from decimal import Decimal

import fakeredis
import orjson

from app.market.cache import QuoteCache
from app.market.quote import KEEPALIVE_CHANNEL, STATUS_CHANNEL, TICKS_CHANNEL, QuoteStatus
from tests.market_fakes import NOW, tick_msg


def test_tick_sets_quote_and_ok():
    c = QuoteCache()
    c.apply_tick(tick_msg(bid="1.08000", ask="1.08002"))
    q = c.get("EURUSD")
    assert q.bid == Decimal("1.08000") and q.status == QuoteStatus.OK


def test_newer_arrival_wins_even_after_a_gateway_clock_step_back():
    """An NTP step-back on the gateway gives newer ticks EARLIER stamps. A timestamp
    filter would discard them and freeze the old price; arrival order must win."""
    c = QuoteCache()
    c.apply_tick(tick_msg(bid="1.08000", r=NOW))
    c.apply_tick(tick_msg(bid="1.08500", ask="1.08502", r=NOW - 2000))
    assert c.get("EURUSD").bid == Decimal("1.08500")


def test_expire_marks_quiet_quotes_stale_locally():
    t = {"now": 0}
    c = QuoteCache(clock_ms=lambda: t["now"])
    c.apply_tick(tick_msg("EURUSD"))
    c.apply_tick(tick_msg("GBPUSD", "1.26000", "1.26002"))
    seen = []
    c.add_listener(lambda q: seen.append((q.symbol, q.status)))
    t["now"] = 2000
    c.apply_keepalive(["GBPUSD"], NOW + 2000)
    t["now"] = 3500
    c.expire(lambda s: 3000)
    assert c.get("EURUSD").status == QuoteStatus.STALE  # silent for 3.5 s
    assert c.get("GBPUSD").status == QuoteStatus.OK  # keepalive 1.5 s ago
    assert seen == [("EURUSD", QuoteStatus.STALE)]  # pushed to clients
    c.apply_tick(tick_msg("EURUSD", r=NOW + 3500))
    assert c.get("EURUSD").status == QuoteStatus.OK


def test_same_ms_ticks_apply_in_arrival_order():
    c = QuoteCache()
    c.apply_tick(tick_msg(bid="1.08000", r=NOW))
    c.apply_tick(tick_msg(bid="1.08001", r=NOW))
    assert c.get("EURUSD").bid == Decimal("1.08001")


def test_status_transitions_and_tick_restores_ok():
    c = QuoteCache()
    c.apply_tick(tick_msg())
    c.apply_status("EURUSD", QuoteStatus.SUSPECT)
    assert c.get("EURUSD").status == QuoteStatus.SUSPECT
    c.apply_tick(tick_msg(r=NOW + 1))
    assert c.get("EURUSD").status == QuoteStatus.OK


def test_keepalive_refreshes_time_not_price():
    c = QuoteCache()
    c.apply_tick(tick_msg(bid="1.08000"))
    c.apply_status("EURUSD", QuoteStatus.STALE)
    c.apply_keepalive(["EURUSD", "UNKNOWN"], NOW + 2000)
    q = c.get("EURUSD")
    assert q.received_ts_ms == NOW + 2000 and q.bid == Decimal("1.08000") and q.status == QuoteStatus.OK
    assert c.get("UNKNOWN") is None


def test_listeners_notified_and_isolated_from_errors():
    c = QuoteCache()
    seen = []
    c.add_listener(lambda q: 1 / 0)  # a broken listener must not stop the others
    c.add_listener(lambda q: seen.append((q.symbol, q.status)))
    c.apply_tick(tick_msg())
    c.apply_status("EURUSD", QuoteStatus.STALE)
    c.apply_status("EURUSD", QuoteStatus.STALE)  # no-op: unchanged
    assert seen == [("EURUSD", QuoteStatus.OK), ("EURUSD", QuoteStatus.STALE)]


def test_mark_all_stale():
    c = QuoteCache()
    c.apply_tick(tick_msg("EURUSD"))
    c.apply_tick(tick_msg("GBPUSD", "1.26000", "1.26002"))
    c.mark_all_stale()
    assert {q.status for q in c.all()} == {QuoteStatus.STALE}


def test_malformed_hash_ignored():
    c = QuoteCache()
    c.apply_hash("EURUSD", {"bid": "x"})
    assert c.get("EURUSD") is None


async def _wait(pred, timeout=2.0):
    async with asyncio.timeout(timeout):
        while not pred():
            await asyncio.sleep(0.01)


async def test_run_bootstraps_from_hashes_then_follows_pubsub():
    r = fakeredis.FakeAsyncRedis()
    await r.hset("kt5:quote:EURUSD", mapping={"bid": "1.08000", "ask": "1.08002", "high": "", "low": "",
                                               "ts": str(NOW), "rts": str(NOW), "seq": "1", "status": "OK"})
    c = QuoteCache()
    ready = asyncio.Event()
    task = asyncio.create_task(c.run(r, on_ready=ready.set))
    try:
        await asyncio.wait_for(ready.wait(), 2)
        assert c.connected and c.get("EURUSD").bid == Decimal("1.08000")
        await r.publish(TICKS_CHANNEL, orjson.dumps(tick_msg(bid="1.08010", r=NOW + 5)))
        await _wait(lambda: c.get("EURUSD").bid == Decimal("1.08010"))
        await r.publish(STATUS_CHANNEL, orjson.dumps({"s": "EURUSD", "status": "SUSPECT", "at": NOW + 6}))
        await _wait(lambda: c.get("EURUSD").status == QuoteStatus.SUSPECT)
        await r.publish(KEEPALIVE_CHANNEL, orjson.dumps({"s": ["EURUSD"], "r": NOW + 9}))
        await _wait(lambda: c.get("EURUSD").received_ts_ms == NOW + 9)
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    assert not c.connected and c.get("EURUSD").status == QuoteStatus.STALE  # stopped => fail-safe


async def test_redis_failure_marks_everything_stale_and_retries():
    class BrokenRedis:
        attempts = 0

        def pubsub(self):
            BrokenRedis.attempts += 1
            raise ConnectionError("redis down")

    c = QuoteCache()
    c.apply_tick(tick_msg())
    c.connected = True
    task = asyncio.create_task(c.run(BrokenRedis(), max_backoff_s=0.05))  # type: ignore[arg-type]
    await asyncio.sleep(0.3)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    assert c.get("EURUSD").status == QuoteStatus.STALE and not c.connected
    assert BrokenRedis.attempts >= 2  # kept retrying


def test_keepalive_notifies_only_when_status_changes():
    c = QuoteCache()
    seen = []
    c.add_listener(lambda q: seen.append(q.status))
    c.apply_tick(tick_msg())
    c.apply_keepalive(["EURUSD"], NOW + 1000)  # OK -> OK: silent
    c.apply_status("EURUSD", QuoteStatus.STALE)
    c.apply_keepalive(["EURUSD"], NOW + 2000)  # STALE -> OK: notify
    assert seen == [QuoteStatus.OK, QuoteStatus.STALE, QuoteStatus.OK]
    assert c.get("EURUSD").received_ts_ms == NOW + 2000


def test_status_only_hash_is_normal_not_malformed(caplog):
    c = QuoteCache()
    c.apply_hash("EURUSD", {"status": "STALE"})  # gateway startup, no price yet
    assert c.get("EURUSD") is None and "malformed" not in caplog.text
