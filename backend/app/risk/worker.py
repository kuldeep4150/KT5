"""Risk worker:  python -m app.risk.worker   (run ONE instance)

* every `risk_interval_ms` (500): margin-call transitions and stop-outs
* every `margin_recalc_interval_s` (60): re-price held margin at current rates
* every minute: due swap rollovers (idempotent; catches up 3 days after downtime)

An account that raises is skipped (and logged once a minute) while the others are still
processed; the health check then reports the worker unhealthy until it is fixed.

A second instance is safe (every action re-checks under the account lock) but wasteful.
"""

from __future__ import annotations

import asyncio
import logging

from app.core.heartbeat import beat
from app.core.lifecycle import run_service
from app.risk.service import RiskService

log = logging.getLogger(__name__)


async def run(risk: RiskService, *, interval_ms: int = 500, margin_recalc_s: int = 60, swap_check_s: int = 60) -> None:
    loop = asyncio.get_running_loop()
    next_margin = next_swap = loop.time()
    while True:
        try:
            failures = risk.failures
            stats = await risk.run_once()
            if stats["stop_outs"]:
                log.warning("risk pass: %s", stats)
            now = loop.time()
            if now >= next_margin:
                n = await risk.recalc_margins()
                if n:
                    log.info("re-priced margin on %d positions", n)
                next_margin = now + margin_recalc_s
            if now >= next_swap:
                n = await risk.run_due_rollovers()
                if n:
                    log.info("charged swap on %d positions", n)
                next_swap = now + swap_check_s
            if risk.failures == failures:
                beat("risk")  # only after a pass that processed every account
        except Exception:
            log.exception("risk pass failed")
        await asyncio.sleep(interval_ms / 1000)


async def main() -> None:
    from redis.asyncio import Redis

    from app.core.config import get_settings
    from app.db.session import SessionLocal, engine
    from app.engine.service import TradingEngine
    from app.finance.fx import LiveRates
    from app.market.cache import QuoteCache
    from app.market.prices import PriceService
    from app.market.pricing import PricingHolder, load_pricing
    from app.services.account_state import load_fx_pairs

    st = get_settings()
    redis = Redis.from_url(str(st.redis_url), health_check_interval=5, socket_keepalive=True)
    pricing = PricingHolder(await load_pricing(SessionLocal))
    cache = QuoteCache()
    pairs = await load_fx_pairs(SessionLocal)
    trading = TradingEngine(PriceService(cache, pricing), LiveRates(cache.get, pairs),
                            LiveRates(cache.get, pairs, allow_stale=True))
    risk = RiskService(SessionLocal, trading, swap_rollover_hour_utc=st.swap_rollover_hour_utc)
    tasks = [asyncio.create_task(cache.run(redis)),
             asyncio.create_task(cache.expiry_loop(lambda s: pricing().stale_after_ms(s))),
             asyncio.create_task(pricing.refresh_loop(SessionLocal, st.pricing_refresh_s)),
             asyncio.create_task(run(risk, interval_ms=st.risk_interval_ms,
                                     margin_recalc_s=st.margin_recalc_interval_s))]
    try:
        await asyncio.gather(*tasks)
    finally:
        for t in tasks:
            t.cancel()
        await redis.aclose()
        await engine.dispose()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    run_service(main)
