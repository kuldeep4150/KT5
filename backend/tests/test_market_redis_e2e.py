"""Whole price path with real components and an in-memory Redis:

bridge (protocol client) -> gateway TCP -> RedisQuoteSink -> Redis (fakeredis)
  -> QuoteCache.run (pub/sub + hash bootstrap) -> MarketDataHub -> client
  and  -> PriceService.executable (what the engine will use)

This is the Redis key/channel/format contract between the gateway and the API.
"""

import asyncio
from decimal import Decimal

import fakeredis

from app.gateway.registry import InstrumentRegistry
from app.gateway.service import GatewayConfig, GatewayService
from app.gateway.sinks import RedisQuoteSink
from app.gateway.stale import StaleMonitor
from app.market.cache import QuoteCache
from app.market.hub import MarketDataHub
from app.market.prices import PriceRejection, PriceService
from tests.gateway_fakes import FakeClock, MemoryHealth, MemoryTicks, instrument
from tests.market_fakes import STD, FakeWS, table
from tests.test_gateway_service import Bridge


async def _until(pred, timeout=3.0):
    async with asyncio.timeout(timeout):
        while not pred():
            await asyncio.sleep(0.01)


async def test_feed_to_client_and_engine_through_redis():
    redis = fakeredis.FakeAsyncRedis()
    clock = FakeClock()
    registry = InstrumentRegistry([instrument(1, "EURUSD", 5, stale_ms=3000)])
    sink, health = RedisQuoteSink(redis), MemoryHealth()
    stale = StaleMonitor(registry, sink, health, clock)
    gw = GatewayService(GatewayConfig(heartbeat_timeout_ms=5000), registry, sink, MemoryTicks(), health,
                        stale, clock_ms=clock)
    server = await gw.start("127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]

    cache = QuoteCache(clock_ms=clock)  # same fake clock, advanced in lockstep
    ready = asyncio.Event()
    cache_task = asyncio.create_task(cache.run(redis, on_ready=ready.set))
    await asyncio.wait_for(ready.wait(), 2)
    prices = PriceService(cache, table)
    hub = MarketDataHub(cache, table, flush_ms=10)
    ws = FakeWS()
    hub_task = asyncio.create_task(hub.serve(ws, STD, "STANDARD-USD"))
    ws.client({"op": "subscribe", "symbols": ["EURUSD"]})

    b = Bridge(*await asyncio.open_connection("127.0.0.1", port))
    try:
        assert (await b.hello())["type"] == "welcome"

        # 1. tick -> Redis -> cache -> client (group-priced) and engine
        await b.ticks(["EURUSD", "1.08000", "1.08002", "", "", clock.now, 0])
        await _until(lambda: ws.quotes())
        assert ws.quotes()[-1]["b"] == "1.07995"
        r = prices.executable(STD, "EURUSD")
        assert r.ok and r.quote.ask == Decimal("1.08007")

        # 2. keepalive keeps a quiet symbol executable past stale_after_ms
        clock.now += 2500
        await b.ticks(["EURUSD", "1.08000", "1.08002", "", "", clock.now - 2500, 1])
        await _until(lambda: cache.get("EURUSD").received_ts_ms == clock.now)
        clock.now += 1000
        assert prices.executable(STD, "EURUSD").ok
        assert len(ws.quotes()) == 1  # keepalive is not a tick: nothing pushed to the client

        # 3. spike -> SUSPECT reaches the engine and the client
        await b.ticks(["EURUSD", "0.10800", "0.10802", "", "", clock.now, 0])
        await _until(lambda: prices.executable(STD, "EURUSD").rejection == PriceRejection.PRICE_SUSPECT)
        await _until(lambda: ws.quotes()[-1]["st"] == "SUSPECT")
        assert ws.quotes()[-1]["b"] == "1.07995"  # glitch price never shown

        # 4. a cache started now bootstraps the same state from the Redis hash
        late = QuoteCache()
        late_ready = asyncio.Event()
        late_task = asyncio.create_task(late.run(redis, on_ready=late_ready.set))
        await asyncio.wait_for(late_ready.wait(), 2)
        assert late.get("EURUSD").bid == Decimal("1.08000") and late.get("EURUSD").status.value == "SUSPECT"
        late_task.cancel()
        await asyncio.gather(late_task, return_exceptions=True)
    finally:
        b.w.close()
        ws.inbox.put_nowait("__disconnect__")
        await asyncio.gather(hub_task, return_exceptions=True)
        cache_task.cancel()
        await asyncio.gather(cache_task, return_exceptions=True)
        server.close()
        await server.wait_closed()
