"""The gateway beside a distant Redis and database: the bridge reader must never wait for them."""

from __future__ import annotations

import asyncio
import time
from decimal import Decimal

from app.gateway.sinks import DbHealthStore, QueuedQuoteSink
from app.market.quote import Quote, QuoteStatus


class SlowRedis:
    def __init__(self, delay: float = 0.0, fail: bool = False) -> None:
        self.delay, self.fail = delay, fail
        self.trips: list[list[tuple]] = []

    def pipeline(self, transaction: bool = False):
        redis, ops = self, []

        class Pipe:
            def hset(self, key, field=None, value=None, mapping=None):
                ops.append(("hset", key, mapping or {field: value}))

            def publish(self, channel, data):
                ops.append(("publish", channel, data))

            def __len__(self):
                return len(ops)

            async def execute(self):
                await asyncio.sleep(redis.delay)
                if redis.fail:
                    raise ConnectionError("down")
                redis.trips.append(ops)

        return Pipe()


def _quote(seq: int, symbol: str = "EURUSD") -> Quote:
    return Quote(instrument_id=1, symbol=symbol, bid=Decimal("1.1"), ask=Decimal("1.2"), high=None, low=None,
                 source_ts_ms=seq, received_ts_ms=seq, sequence=seq)


def _published(redis: SlowRedis) -> list[int]:
    return [int(op[2]["seq"]) for trip in redis.trips for op in trip if op[0] == "hset" and "seq" in op[2]]


async def test_a_slow_redis_does_not_delay_the_reader_or_build_a_backlog():
    redis = SlowRedis(delay=0.175)
    sink = QueuedQuoteSink(redis)
    task = asyncio.create_task(sink.run())
    waits = []
    for seq in range(60):  # 20 frames a second for three seconds
        start = time.monotonic()
        await sink.publish([_quote(seq)])
        waits.append(time.monotonic() - start)
        await asyncio.sleep(0.05)
    finished = time.monotonic()
    while len(_published(redis)) < 60:
        await asyncio.sleep(0.01)
    task.cancel()
    assert max(waits) < 0.02
    assert time.monotonic() - finished < 0.6  # caught up within about two round trips
    assert _published(redis) == list(range(60)) and sink.dropped == 0  # all of them, in order
    assert len(redis.trips) < 30  # sent together


async def test_an_old_price_is_never_published_late_and_its_keepalives_wait_for_a_new_one():
    now = [100.0]
    redis = SlowRedis()
    sink = QueuedQuoteSink(redis, max_age_s=2, clock=lambda: now[0])
    await sink.publish([_quote(1)])
    now[0] += 3
    await sink.touch(["EURUSD", "GBPUSD"], 5)
    await sink.set_status("EURUSD", QuoteStatus.OK, 5)
    await sink.set_status("EURUSD", QuoteStatus.STALE, 6)
    await sink.flush()
    assert _published(redis) == [] and sink.dropped == 1
    touched = [op for op in redis.trips[0] if op[0] == "hset"]
    assert [(op[1].endswith("GBPUSD"), op[2].get("status")) for op in touched] == [(True, "OK"), (False, "STALE")]
    await sink.publish([_quote(2)])
    await sink.touch(["EURUSD"], 7)
    await sink.flush()
    assert _published(redis) == [2] and any(op[2].get("rts") == "7" for op in redis.trips[1] if op[0] == "hset")


async def test_prices_lost_to_a_redis_failure_are_not_kept_alive():
    redis = SlowRedis(fail=True)
    sink = QueuedQuoteSink(redis)
    await sink.publish([_quote(1)])
    await sink.flush()
    redis.fail = False
    await sink.touch(["EURUSD"], 2)
    await sink.flush()
    assert redis.trips == []


class _Session:
    def __init__(self, log: list) -> None:
        self.log = log

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    def begin(self):
        self.log.append("tx")
        return self

    async def execute(self, statement):
        self.log.append(statement)


async def test_health_writes_waiting_together_share_a_transaction_and_keep_only_the_latest_activity():
    log: list = []
    store = DbHealthStore(lambda: _Session(log))
    for seq in range(50):
        store.activity(1, seq, 1000 + seq, 1000 + seq)
    assert store._q.qsize() == 1
    task = asyncio.create_task(store.run())
    await asyncio.sleep(0.05)
    task.cancel()
    assert log.count("tx") == 1 and len(log) == 2
    assert log[1].compile().params["last_sequence"] == 49
    store.activity(1, 50, None, None)
    assert store._q.qsize() == 1  # a new write once the last one has gone
