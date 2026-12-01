"""Bars (gateway aggregation + chart endpoint), specs and the margin estimate, on real PostgreSQL."""

from __future__ import annotations

import os
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import fakeredis
import httpx
import pytest
from sqlalchemy import delete, select, text

from app.api.market import MarketServices
from app.gateway.bars import BarAggregator
from app.main import create_app
from app.market.hub import MarketDataHub
from app.market.quote import Quote
from app.models import Bar, Order
from tests.test_engine_db import env  # noqa: F401  (fixture)

DSN = os.environ.get("KT5_TEST_DATABASE_URL")
pytestmark = [pytest.mark.db, pytest.mark.skipif(not DSN, reason="KT5_TEST_DATABASE_URL not set")]
D = Decimal


def _q(iid: int, bid: str, ts: datetime, ask: str | None = None) -> Quote:
    ms = int(ts.timestamp() * 1000)
    return Quote(iid, "X", D(bid), D(ask or bid), None, None, ms, ms, ms)


@pytest.fixture
async def clean_bars(env):  # noqa: F811
    """USDJPY bars far in the past are ours alone; remove them afterwards."""
    async with env.sm() as s:
        iid = (await s.execute(text("SELECT id FROM instruments WHERE symbol='USDJPY'"))).scalar()
    base = datetime(2020, 3, 2, 10, 0, tzinfo=UTC)  # a Monday

    async def wipe():
        async with env.sm() as s, s.begin():
            await s.execute(delete(Bar).where(Bar.instrument_id == iid, Bar.open_time < datetime(2021, 1, 1, tzinfo=UTC)))

    await wipe()
    yield iid, base
    await wipe()


async def test_aggregator_builds_m1_bars_and_merges_after_restart(env, clean_bars):  # noqa: F811
    iid, t = clean_bars
    agg = BarAggregator(env.sm, {iid: 3})
    agg.on_quotes([_q(iid, "107.100", t, "107.110"), _q(iid, "107.300", t + timedelta(seconds=10)),
                   _q(iid, "107.050", t + timedelta(seconds=20))])
    await agg.flush()
    # gateway restarts mid-minute: a fresh aggregator must not overwrite open/high/low
    again = BarAggregator(env.sm, {iid: 3})
    again.on_quotes([_q(iid, "107.200", t + timedelta(seconds=40)), _q(iid, "107.400", t + timedelta(seconds=65))])
    await again.flush()
    again.on_quotes([_q(iid, "999.000", t + timedelta(seconds=30))])  # late tick for a closed minute: ignored
    await again.flush()
    async with env.sm() as s:
        rows = (await s.scalars(select(Bar).where(Bar.instrument_id == iid, Bar.open_time >= t,
                                                  Bar.open_time < t + timedelta(minutes=5))
                                .order_by(Bar.open_time))).all()
    assert [(r.open, r.high, r.low, r.close) for r in rows] == [
        (D("107.100"), D("107.300"), D("107.050"), D("107.200")),
        (D("107.400"), D("107.400"), D("107.400"), D("107.400"))]
    assert rows[0].tick_volume >= 3


def _client(env):  # noqa: F811
    market = MarketServices(cache=env.cache, pricing=lambda: env.table, prices=env.engine.prices,
                            hub=MarketDataHub(env.cache, lambda: env.table), default_group="STANDARD-USD",
                            rates=env.engine.rates, display_rates=env.engine.display_rates)
    app = create_app(market, sessionmaker=env.sm, redis=fakeredis.FakeAsyncRedis())
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t")


async def test_bars_endpoint_rolls_up_and_applies_group_markup(env, clean_bars):  # noqa: F811
    iid, t = clean_bars
    agg = BarAggregator(env.sm, {iid: 3})
    for i, px in enumerate(["107.100", "107.500", "106.900", "107.200", "107.600", "107.000", "108.000"]):
        agg.on_quotes([_q(iid, px, t + timedelta(minutes=i * 2))])  # minutes 0,2,4,6,8,10,12
        await agg.flush()
    async with _client(env) as c:
        end = int((t + timedelta(hours=1)).timestamp())
        m5 = (await c.get(f"/api/v1/market/bars?symbol=USDJPY&tf=M5&limit=100&to={end}")).json()
        assert [(b["o"], b["h"], b["l"], b["c"]) for b in m5["bars"]] == [
            ("107.100", "107.500", "106.900", "106.900"),  # 10:00-10:05 : min 0,2,4
            ("107.200", "107.600", "107.200", "107.600"),  # 10:05-10:10 : min 6,8
            ("107.000", "108.000", "107.000", "108.000")]  # 10:10-10:15 : min 10,12
        assert m5["bars"][0]["t"] == int(t.timestamp())
        d1 = (await c.get(f"/api/v1/market/bars?symbol=USDJPY&tf=D1&limit=10&to={end}")).json()["bars"]
        assert [(b["o"], b["h"], b["l"], b["c"]) for b in d1] == [("107.100", "108.000", "106.900", "108.000")]
        w1 = (await c.get(f"/api/v1/market/bars?symbol=USDJPY&tf=W1&limit=10&to={end}")).json()["bars"]
        assert w1[0]["t"] == int(datetime(2020, 3, 2, tzinfo=UTC).timestamp())  # weeks start Monday
        assert (await c.get("/api/v1/market/bars?symbol=NOPE")).status_code == 404
        assert (await c.get("/api/v1/market/bars?symbol=USDJPY&tf=M2")).status_code == 422


async def test_specs_list_tradable_symbols(env):  # noqa: F811
    async with _client(env) as c:
        rows = (await c.get("/api/v1/market/specs")).json()
    eur = next(r for r in rows if r["symbol"] == "EURUSD")
    assert (eur["digits"], eur["contract_size"], eur["volume_min"], eur["volume_step"]) == (5, "100000", "0.01", "0.01")
    assert eur["max_deviation_points"] == 50  # the order window shows the default it will get
    assert eur["spread_markup_points"] == 10 and eur["trade_mode"] == "FULL"


async def test_order_check_estimates_without_placing_anything(env):  # noqa: F811
    async with _client(env) as c:
        email = f"c-{uuid.uuid4().hex[:8]}@example.com"
        await c.post("/api/v1/auth/register", json={"email": email, "password": "check-order-pw1", "phone": "+919800000000", "full_name": "C"})
        tok = (await c.post("/api/v1/auth/login", json={"email": email, "password": "check-order-pw1"})).json()
        h = {"Authorization": f"Bearer {tok['access_token']}"}
        login = (await c.post("/api/v1/accounts", json={"account_type": "STANDARD"}, headers=h)).json()["login"]
        from app.services import ledger

        await env.tx(ledger.deposit, login=login, amount_usd="2000", idempotency_key=uuid.uuid4().hex)
        url = f"/api/v1/accounts/{login}/orders/check"
        ok = (await c.post(url, headers=h, json={"symbol": "EURUSD", "type": "BUY", "volume": "1"})).json()
        assert (ok["price"], ok["margin"], ok["commission"], ok["leverage"]) == ("1.08007", "1080.01", "3.50", 100)
        assert ok["ok"] and ok["price_live"] and ok["free_margin_after"] == "916.49"
        big = (await c.post(url, headers=h, json={"symbol": "EURUSD", "type": "BUY", "volume": "5"})).json()
        assert not big["ok"] and big["error"] == "NOT_ENOUGH_MONEY" and big["margin"] == "5400.05"
    async with env.sm() as s:
        assert (await s.scalars(select(Order).where(Order.account_login == login))).all() == []
