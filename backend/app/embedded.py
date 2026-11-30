"""The trigger, risk and price-alert workers inside the API process (KT5_RUN_WORKERS=true).

A second copy elsewhere is harmless: every action is re-checked under the account lock."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable

from sqlalchemy.ext.asyncio import async_sessionmaker

from app.alerts import AlertWorker
from app.core.config import Settings
from app.engine.service import TradingEngine
from app.engine.worker import TriggerWorker
from app.market.cache import QuoteCache
from app.market.pricing import PricingHolder
from app.risk import worker as risk_worker
from app.risk.service import RiskService

log = logging.getLogger(__name__)


async def keep_running(name: str, work: Callable[[], Awaitable[None]], pause_s: float = 1.0) -> None:
    """A database outage must not end protection for good."""
    while True:
        try:
            await work()
        except Exception:
            log.exception("%s stopped; restarting", name)
        await asyncio.sleep(pause_s)


def start_workers(st: Settings, sm: async_sessionmaker, engine: TradingEngine, risk: RiskService,
                  cache: QuoteCache, pricing: PricingHolder) -> list[asyncio.Task]:
    trigger = TriggerWorker(sm, engine, cache, pricing, min_interval_ms=100, touch=True)
    alerts = AlertWorker(sm, cache, pricing, engine.clock)
    log.info("running the trigger, risk and price-alert workers in this process")
    return [
        asyncio.create_task(keep_running("trigger", trigger.run), name="trigger"),
        asyncio.create_task(keep_running("risk", lambda: risk_worker.run(
            risk, interval_ms=max(st.risk_interval_ms, 1000), margin_recalc_s=st.margin_recalc_interval_s)),
            name="risk"),
        asyncio.create_task(keep_running("alerts", alerts.run), name="alerts"),
    ]
