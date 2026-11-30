"""Run the market gateway:  python -m app.gateway"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import ssl
from decimal import Decimal, InvalidOperation

from redis.asyncio import Redis

from app.core.config import get_settings
from app.core.heartbeat import beat
from app.core.lifecycle import run_service
from app.db.session import SessionLocal, engine
from app.gateway.bars import BarAggregator
from app.gateway.contracts import ContractSizeSync
from app.gateway.registry import InstrumentInfo, InstrumentRegistry, load_instruments, refresh_loop
from app.gateway.service import GatewayConfig, GatewayService, wall_clock_ms
from app.gateway.sinks import DbHealthStore, DbTickStore, QueuedQuoteSink
from app.gateway.spike import SpikeFilter
from app.gateway.stale import StaleMonitor
from app.gateway.validator import ValidationConfig
from app.market.quote import quote_key

log = logging.getLogger("kt5.gateway")


class _NullTickStore:
    def enqueue(self, source_id: int, quotes: list) -> None:  # noqa: ARG002
        return None


async def seed_spike_reference(spike: SpikeFilter, instruments: list[InstrumentInfo], redis: Redis) -> int:
    """Start the spike filter from the last published quote, so a bad first tick
    after a restart is still caught. Missing/unreadable quotes are skipped."""
    seeded = 0
    for inst in instruments:
        try:
            h = await redis.hgetall(quote_key(inst.symbol))
            if h.get(b"bid") and h.get(b"ask"):
                spike.seed(inst.id, Decimal(h[b"bid"].decode()), Decimal(h[b"ask"].decode()))
                seeded += 1
        except (InvalidOperation, ValueError):
            log.warning("could not seed spike reference for %s", inst.symbol)
    return seeded


async def heartbeat_loop(redis: Redis, interval_s: float = 5) -> None:
    """Healthy = the event loop turns and Redis answers (without it nobody gets prices)."""
    while True:
        try:
            await asyncio.wait_for(redis.ping(), interval_s)
            beat("gateway")
        except Exception as exc:
            log.warning("redis ping failed: %s", exc)
        await asyncio.sleep(interval_s)


async def main() -> None:
    st = get_settings()
    redis = Redis.from_url(str(st.redis_url))
    await redis.ping()

    registry = InstrumentRegistry(await load_instruments(SessionLocal))
    log.info("loaded %d instruments", len(registry.all()))

    sink = QueuedQuoteSink(redis)
    health = DbHealthStore(SessionLocal)
    tick_store = (DbTickStore(SessionLocal, batch=st.tick_flush_batch, interval_ms=st.tick_flush_interval_ms,
                              queue_max=st.tick_queue_max) if st.persist_ticks else _NullTickStore())
    stale = StaleMonitor(registry, sink, health, wall_clock_ms, st.stale_check_interval_ms)
    cfg = GatewayConfig(
        max_frame_bytes=st.gateway_max_frame_bytes, auth_timeout_ms=st.gateway_auth_timeout_ms,
        max_pending_auth=st.gateway_max_pending_auth,
        max_pending_auth_per_ip=st.gateway_max_pending_auth_per_ip, heartbeat_ms=st.bridge_heartbeat_ms,
        heartbeat_timeout_ms=st.bridge_heartbeat_timeout_ms, spike_hold_max_ms=st.spike_hold_max_ms,
        validation=ValidationConfig(max_age_ms=st.tick_max_age_ms, max_future_ms=st.tick_max_future_ms),
    )
    spike = SpikeFilter(st.spike_hold_max_ms)
    log.info("spike filter seeded from redis for %d instruments",
             await seed_spike_reference(spike, registry.all(), redis))
    bars = BarAggregator(SessionLocal, {i.id: i.digits for i in registry.all()})
    contracts = ContractSizeSync(SessionLocal, registry)
    service = GatewayService(cfg, registry, sink, tick_store, health, stale, spike=spike, bars=bars,
                             contracts=contracts)

    ssl_ctx = None
    if st.gateway_tls_enabled:
        ssl_ctx = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
        ssl_ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        ssl_ctx.load_cert_chain(st.gateway_tls_cert, st.gateway_tls_key)

    tasks = [
        asyncio.create_task(sink.run(), name="quotes"),
        asyncio.create_task(heartbeat_loop(redis), name="heartbeat"),
        asyncio.create_task(bars.run(), name="bars"),
        asyncio.create_task(contracts.run(), name="contracts"),
        asyncio.create_task(stale.run(), name="stale"),
        asyncio.create_task(health.run(), name="health"),
        asyncio.create_task(refresh_loop(registry, SessionLocal, st.instrument_refresh_s), name="registry"),
    ]
    if isinstance(tick_store, DbTickStore):
        tasks.append(asyncio.create_task(tick_store.run(), name="ticks"))

    server = await service.start(st.gateway_host, st.gateway_port, ssl_ctx)
    try:
        await service.serve(server)
    finally:
        for t in tasks:
            t.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await asyncio.gather(*tasks, return_exceptions=True)
        await sink.flush()  # the final STALE marks
        await health.drain()
        await redis.aclose()
        await engine.dispose()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    run_service(main)
