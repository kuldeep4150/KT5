"""The whole KT5 backend in ONE process, for local development of the web terminal.

    python scripts/dev_stack.py              # simulated prices
    python scripts/dev_stack.py --no-sim     # wait for a real MT5 bridge on 127.0.0.1:7400

Runs: market gateway + simulated price bridge, API (http://127.0.0.1:8000),
trigger worker and risk worker. Needs PostgreSQL only; Redis is replaced by an
in-memory fake. Creates and migrates the `kt5_dev` database, seeds synthetic
chart history and a demo login (scripts/dev_seed.json).

NOT for production: one process, fake Redis, invented prices.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import random
import secrets
import sys
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
DB_URL = os.environ.get("KT5_DEV_DATABASE_URL", "postgresql+asyncpg://kt5:kt5@127.0.0.1:5433/kt5_dev")
API_PORT = int(os.environ.get("KT5_DEV_API_PORT", "8000"))
GATEWAY_PORT = int(os.environ.get("KT5_DEV_GATEWAY_PORT", "7400"))
os.environ["KT5_DATABASE_URL"] = DB_URL  # before app imports read settings
os.environ.setdefault("KT5_EMAIL_LOG_CODES", "true")  # new users confirm a code, printed here instead of emailed
sys.path[:0] = [str(BACKEND), str(BACKEND / "scripts")]
os.chdir(BACKEND)

import asyncpg  # noqa: E402
import fakeredis  # noqa: E402
import uvicorn  # noqa: E402
from bridge_sim import START  # noqa: E402
from sqlalchemy import delete, insert, select  # noqa: E402
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine  # noqa: E402

from app.alerts import AlertWorker  # noqa: E402
from app.api.market import MarketServices  # noqa: E402
from app.core.config import get_settings  # noqa: E402
from app.engine.worker import TriggerWorker  # noqa: E402
from app.finance.fx import LiveRates  # noqa: E402
from app.gateway.auth import generate_api_key, hash_api_key  # noqa: E402
from app.gateway.bars import BarAggregator  # noqa: E402
from app.gateway.contracts import ContractSizeSync  # noqa: E402
from app.gateway.registry import InstrumentRegistry, load_instruments  # noqa: E402
from app.gateway.service import GatewayConfig, GatewayService, wall_clock_ms  # noqa: E402
from app.gateway.sinks import DbHealthStore, RedisQuoteSink  # noqa: E402
from app.gateway.stale import StaleMonitor  # noqa: E402
from app.main import build_market, create_app  # noqa: E402
from app.market.cache import QuoteCache  # noqa: E402
from app.market.pricing import PricingHolder, load_pricing  # noqa: E402
from app.models import Bar, BridgeSource  # noqa: E402
from app.models.enums import AccountType, BridgeStatus, Timeframe, UserRole  # noqa: E402
from app.risk import worker as risk_worker  # noqa: E402
from app.services import auth as auth_svc  # noqa: E402
from app.services import ledger  # noqa: E402
from app.services.account_state import load_fx_pairs  # noqa: E402
from app.services.accounts import open_account  # noqa: E402

log = logging.getLogger("kt5.dev")
USE_SIM = "--no-sim" not in sys.argv[1:]
HISTORY_DAYS = 7


class _NoTickStore:
    def enqueue(self, source_id: int, quotes: list) -> None:
        return None


async def ensure_database() -> None:
    url = DB_URL.replace("postgresql+asyncpg://", "postgresql://")
    base, name = url.rsplit("/", 1)
    if not name.endswith("_dev"):
        raise SystemExit(f"refusing to run the dev stack against {name!r}: use a database ending in _dev")
    try:
        conn = await asyncpg.connect(f"{base}/postgres")
    except OSError as exc:
        raise SystemExit(f"PostgreSQL isn't reachable at {base.split('@')[-1]}: {exc}") from None
    try:
        if not await conn.fetchval("SELECT 1 FROM pg_database WHERE datname = $1", name):
            await conn.execute(f'CREATE DATABASE "{name}"')
            log.info("created database %s", name)
    finally:
        await conn.close()
    proc = await asyncio.create_subprocess_exec(sys.executable, "-m", "alembic", "upgrade", "head")
    if await proc.wait() != 0:
        raise SystemExit("migrations failed")


async def seed_history(sm: async_sessionmaker) -> None:
    """Synthetic M1 bars ending now at the simulator's starting prices (dev database only)."""
    ids = {i.symbol: i for i in await load_instruments(sm)}
    now = datetime.now(UTC).replace(second=0, microsecond=0)
    minutes = HISTORY_DAYS * 24 * 60
    async with sm() as s, s.begin():
        await s.execute(delete(Bar))  # chart data from a previous run
        if not USE_SIM:
            return  # invented history would not join up with real prices
        for symbol, (mid, digits, spread) in START.items():
            inst = ids.get(symbol)
            if inst is None:
                continue
            rng = random.Random(f"{symbol}-{now.date()}")
            end_bid = int(Decimal(mid).scaleb(digits)) - spread // 2
            closes = [0]
            for _ in range(minutes):  # plain random walk: about 1 % range over a week on EURUSD
                closes.append(closes[-1] + int(round(rng.gauss(0, 9))))
            offset = end_bid - closes[-1]
            rows = []
            for k in range(1, minutes + 1):
                o, c = closes[k - 1] + offset, closes[k] + offset
                hi, lo = max(o, c) + rng.randint(0, 9), min(o, c) - rng.randint(0, 9)

                def px(points: int, d: int = digits) -> Decimal:
                    return Decimal(points).scaleb(-d)

                rows.append(dict(instrument_id=inst.id, timeframe=Timeframe.M1,
                                 open_time=now - timedelta(minutes=minutes - k + 1), open=px(o), high=px(hi),
                                 low=px(lo), close=px(c), tick_volume=rng.randint(20, 120), spread_points=spread))
            for start in range(0, len(rows), 2000):
                await s.execute(insert(Bar), rows[start:start + 2000])
    log.info("seeded %d days of M1 history", HISTORY_DAYS)


def demo_logins() -> dict:
    """The local demo logins, created with random passwords on first use."""
    path = BACKEND / "scripts" / "dev_seed.json"
    if not path.exists():
        seed = json.loads(path.with_name("dev_seed.example.json").read_text(encoding="utf-8"))
        seed["password"] = f"dev-{secrets.token_urlsafe(12)}"
        seed["admin"]["password"] = f"dev-{secrets.token_urlsafe(12)}"
        path.write_text(json.dumps(seed, indent=2) + "\n", encoding="utf-8")
        log.info("created %s with new demo passwords", path.name)
    return json.loads(path.read_text(encoding="utf-8"))


async def seed_demo_user(sm: async_sessionmaker) -> str:
    seed = demo_logins()
    async with sm() as s, s.begin():
        if await auth_svc.get_user_by_email(s, seed["email"]) is None:
            user = await auth_svc.register(s, email=seed["email"], password=seed["password"],
                                           full_name=seed["full_name"], country=None, phone=None, ip=None)
            for kind, usd in ((AccountType.STANDARD, "10000"), (AccountType.CENT, "100")):
                acct = await open_account(s, user=user, account_type=kind, leverage=100)
                await ledger.deposit(s, login=acct.login, amount_usd=usd, idempotency_key=f"seed:{acct.login}")
            log.info("created demo user with a STANDARD and a CENT account")
    return seed["email"]


async def seed_demo_admin(sm: async_sessionmaker) -> str:
    seed = demo_logins()["admin"]
    async with sm() as s, s.begin():
        if await auth_svc.get_user_by_email(s, seed["email"]) is None:
            user = await auth_svc.register(s, email=seed["email"], password=seed["password"],
                                           full_name=seed["full_name"], country=None, phone=None, ip=None)
            user.role = UserRole.SUPERADMIN
            log.info("created demo administrator")
    return seed["email"]


async def bridge_key(sm: async_sessionmaker) -> str:
    key = generate_api_key()
    async with sm() as s, s.begin():
        src = await s.scalar(select(BridgeSource).where(BridgeSource.name == "dev-sim"))
        if src is None:
            s.add(BridgeSource(name="dev-sim", api_key_hash=hash_api_key(key), status=BridgeStatus.DISCONNECTED))
        else:
            src.api_key_hash = hash_api_key(key)
    return key


async def main() -> None:
    await ensure_database()
    st = get_settings()
    db = create_async_engine(DB_URL, pool_size=20)
    sm = async_sessionmaker(db, expire_on_commit=False, autoflush=False)
    await seed_history(sm)
    email = await seed_demo_user(sm)
    admin_email = await seed_demo_admin(sm)
    key = await bridge_key(sm) if USE_SIM else None
    redis = fakeredis.FakeAsyncRedis()

    registry = InstrumentRegistry(await load_instruments(sm))
    sink, health = RedisQuoteSink(redis), DbHealthStore(sm)
    stale = StaleMonitor(registry, sink, health, wall_clock_ms)
    bars = BarAggregator(sm, {i.id: i.digits for i in registry.all()})
    contracts = ContractSizeSync(sm, registry)
    gateway = GatewayService(GatewayConfig(), registry, sink, _NoTickStore(), health, stale, bars=bars,
                             contracts=contracts)
    server = await gateway.start("127.0.0.1", GATEWAY_PORT)

    pricing = PricingHolder(await load_pricing(sm))
    cache = QuoteCache()
    market: MarketServices = build_market(cache, pricing, st.ws_default_group)
    pairs = await load_fx_pairs(sm)
    market.rates = LiveRates(cache.get, pairs)
    market.display_rates = LiveRates(cache.get, pairs, allow_stale=True)
    app = create_app(market, sessionmaker=sm, redis=redis)
    trigger = TriggerWorker(sm, app.state.engine, cache, pricing)
    api = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=API_PORT, log_level="warning",
                                        ws_max_size=65536))

    tasks = [asyncio.create_task(c) for c in (
        stale.run(), health.run(), bars.run(), contracts.run(), cache.run(redis),
        cache.expiry_loop(lambda sym: pricing().stale_after_ms(sym)), pricing.refresh_loop(sm, 5),
        trigger.run(), risk_worker.run(app.state.risk),
        AlertWorker(sm, cache, pricing, app.state.engine.clock).run())]
    sim = None
    if key is not None:
        sim = await asyncio.create_subprocess_exec(
            sys.executable, "scripts/bridge_sim.py", "--port", str(GATEWAY_PORT), "--source", "dev-sim", "--key", key,
            "--rate", "40", stdout=asyncio.subprocess.DEVNULL)
    else:
        log.info("no simulator: waiting for an MT5 bridge on 127.0.0.1:%d", GATEWAY_PORT)
    log.info("KT5 dev stack ready: API http://127.0.0.1:%d | demo logins %s and %s (passwords in "
             "scripts/dev_seed.json)", API_PORT, email, admin_email)
    try:
        await api.serve()
    finally:
        if sim is not None and sim.returncode is None:
            sim.terminate()
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        server.close()
        await db.dispose()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    # with a real bridge, its connection and rejection messages are what you need to see
    for noisy in ("app.gateway.stale", "app.gateway.service") if USE_SIM else ():
        logging.getLogger(noisy).setLevel(logging.ERROR)
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
