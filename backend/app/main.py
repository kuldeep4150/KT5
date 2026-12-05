"""KT5 API process:  uvicorn app.main:app --ws-max-size 65536"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator, Awaitable
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.api.accounts import router as accounts_router
from app.api.admin import router as admin_router
from app.api.admin_config import router as admin_config_router
from app.api.admin_email import router as admin_email_router
from app.api.admin_ledger import router as admin_ledger_router
from app.api.admin_ops import router as admin_ops_router
from app.api.admin_risk import router as admin_risk_router
from app.api.admin_system import router as admin_system_router
from app.api.alerts import router as alerts_router
from app.api.auth import router as auth_router
from app.api.charts import router as charts_router
from app.api.deposits import router as deposits_router
from app.api.market import MarketServices, make_authorizer
from app.api.market import router as market_router
from app.api.support import router as support_router
from app.api.trading import router as trading_router
from app.api.wallet import router as wallet_router
from app.api.withdrawals import router as withdrawals_router
from app.core.config import get_settings
from app.core.errors import install_error_handlers
from app.core.ratelimit import RateLimiter
from app.embedded import start_workers
from app.engine.service import TradingEngine
from app.finance.fx import LiveRates
from app.market.cache import QuoteCache
from app.market.hub import MarketDataHub
from app.market.prices import PriceService
from app.market.pricing import PricingHolder, load_pricing
from app.risk.service import RiskService
from app.services.account_state import load_fx_pairs
from app.web import serve_web

log = logging.getLogger("kt5.api")


def build_market(cache: QuoteCache, pricing: PricingHolder, default_group: str) -> MarketServices:
    st = get_settings()
    hub = MarketDataHub(cache, pricing, flush_ms=st.ws_flush_ms, max_symbols=st.ws_max_symbols,
                        send_timeout_s=st.ws_send_timeout_s, max_connections=st.ws_max_connections)
    return MarketServices(cache=cache, pricing=pricing, prices=PriceService(cache, pricing), hub=hub,
                          default_group=default_group)


@asynccontextmanager
async def _lifespan(app: FastAPI) -> AsyncIterator[None]:
    if getattr(app.state, "injected", False):  # tests supply their own services
        yield
        return

    from redis.asyncio import Redis

    from app.db.session import SessionLocal, engine

    if not logging.getLogger().handlers:  # under uvicorn nothing else shows the application's INFO logs
        logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    st = get_settings()
    # health checks + TCP keepalive: a half-open connection must fail loudly, so the
    # cache marks everything STALE instead of serving frozen quotes as OK
    redis = Redis.from_url(str(st.redis_url), health_check_interval=5, socket_keepalive=True,
                           socket_connect_timeout=5)
    pricing = PricingHolder(await load_pricing(SessionLocal))
    if pricing.table.group_id(st.ws_default_group) is None:
        raise RuntimeError(f"KT5_WS_DEFAULT_GROUP {st.ws_default_group!r} does not exist")
    cache = QuoteCache()
    market = build_market(cache, pricing, st.ws_default_group)
    market.hub.authorizer = make_authorizer(SessionLocal, pricing)
    pairs = await load_fx_pairs(SessionLocal)
    market.rates = LiveRates(cache.get, pairs)
    market.display_rates = LiveRates(cache.get, pairs, allow_stale=True)
    app.state.engine = TradingEngine(market.prices, market.rates, market.display_rates)
    app.state.risk = RiskService(SessionLocal, app.state.engine, swap_rollover_hour_utc=st.swap_rollover_hour_utc)
    app.state.redis = redis
    app.state.market = market
    app.state.sessionmaker = SessionLocal
    app.state.limiter = RateLimiter(redis)
    tasks = [
        asyncio.create_task(cache.run(redis), name="quote-cache"),
        asyncio.create_task(cache.expiry_loop(lambda s: pricing().stale_after_ms(s),
                                              st.quote_expiry_interval_ms / 1000), name="quote-expiry"),
        asyncio.create_task(pricing.refresh_loop(SessionLocal, st.pricing_refresh_s), name="pricing"),
    ]
    if st.run_workers:
        tasks += start_workers(st, SessionLocal, app.state.engine, app.state.risk, cache, pricing)
    try:
        yield
    finally:
        for t in tasks:
            t.cancel()
        for t in tasks:
            with contextlib.suppress(asyncio.CancelledError):
                await t
        await redis.aclose()
        await engine.dispose()


async def _ping_db(sm: async_sessionmaker | None) -> None:
    if sm is None:
        raise RuntimeError("no database configured")
    async with sm() as s:
        await s.execute(text("SELECT 1"))


async def _answers(check: Awaitable[Any] | None, timeout_s: float = 2) -> bool:
    if check is None:
        return False
    try:
        await asyncio.wait_for(check, timeout_s)
        return True
    except Exception:
        log.warning("readiness check failed", exc_info=True)
        return False


def create_app(market: MarketServices | None = None, *, sessionmaker: async_sessionmaker | None = None,
               redis: Any = None) -> FastAPI:
    """Production: `create_app()` (services built in the lifespan).
    Tests: pass any of market / sessionmaker / redis to inject them."""
    st = get_settings()
    docs = {} if st.env == "dev" else {"docs_url": None, "redoc_url": None, "openapi_url": None}
    app = FastAPI(title="Pred X Trading Platform", version="0.1.0", lifespan=_lifespan, **docs)
    app.state.injected = market is not None or sessionmaker is not None or redis is not None
    app.state.market = market
    app.state.sessionmaker = sessionmaker
    app.state.redis = redis
    app.state.limiter = RateLimiter(redis) if redis is not None else None
    if market is not None and sessionmaker is not None and market.hub.authorizer is None:
        market.hub.authorizer = make_authorizer(sessionmaker, market.pricing)
    app.state.engine = (TradingEngine(market.prices, market.rates, market.display_rates)
                        if market is not None and market.rates is not None else None)
    app.state.risk = (RiskService(sessionmaker, app.state.engine, swap_rollover_hour_utc=st.swap_rollover_hour_utc)
                      if app.state.engine is not None and sessionmaker is not None else None)

    # Bearer tokens, not cookies: no credentials mode, so CSRF doesn't apply.
    app.add_middleware(CORSMiddleware, allow_origins=st.allowed_origins or ["*"], allow_credentials=False,
                       allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
                       allow_headers=["Authorization", "Content-Type"])
    install_error_handlers(app)
    for r in (auth_router, accounts_router, trading_router, admin_router, admin_ops_router, admin_config_router,
              admin_system_router, admin_risk_router, admin_ledger_router, alerts_router,
              deposits_router, withdrawals_router,
              wallet_router, support_router, admin_email_router, charts_router, market_router):
        app.include_router(r)

    @app.get("/health", tags=["system"])
    async def health() -> dict[str, object]:
        svc: MarketServices | None = app.state.market
        return {"status": "ok", "quotes_live": bool(svc and svc.cache.connected)}

    @app.get("/health/ready", tags=["system"])
    async def ready() -> JSONResponse:
        """503 unless the database and Redis both answer. Missing prices don't make the API
        unready: clients must still be able to sign in and see their accounts when the feed is down."""
        checks = {"database": await _answers(_ping_db(app.state.sessionmaker)),
                  "redis": await _answers(app.state.redis.ping() if app.state.redis is not None else None)}
        ok = all(checks.values())
        return JSONResponse({"status": "ok" if ok else "unavailable", **checks}, status_code=200 if ok else 503)

    if st.web_dir:
        serve_web(app, st.web_dir)  # after all routes
    return app


app = create_app()
