"""Price alerts and the notification list, on real PostgreSQL."""

from __future__ import annotations

import asyncio
import os
from decimal import Decimal

import fakeredis
import httpx
import pytest
from sqlalchemy import delete

from app.alerts import AlertWorker
from app.api.market import MarketServices
from app.core.security import create_access_token
from app.main import create_app
from app.market.hub import MarketDataHub
from app.market.quote import QuoteStatus
from app.models import PriceAlert, TradingAccount, User
from app.models.enums import AlertStatus, OrderType
from tests.test_engine_db import env  # noqa: F401  (fixture)

DSN = os.environ.get("KT5_TEST_DATABASE_URL")
pytestmark = [pytest.mark.db, pytest.mark.skipif(not DSN, reason="KT5_TEST_DATABASE_URL not set")]
D = Decimal


@pytest.fixture
async def api(env):  # noqa: F811
    async with env.sm() as s, s.begin():
        await s.execute(delete(PriceAlert))
    market = MarketServices(cache=env.cache, pricing=lambda: env.table, prices=env.engine.prices,
                            hub=MarketDataHub(env.cache, lambda: env.table), default_group="STANDARD-USD",
                            rates=env.engine.rates, display_rates=env.engine.display_rates)
    app = create_app(market, sessionmaker=env.sm, redis=fakeredis.FakeAsyncRedis())
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        yield c


async def _user(env) -> tuple[int, dict]:  # noqa: F811
    login = await env.account()
    async with env.sm() as s:
        account = await s.get(TradingAccount, login)
        user = await s.get(User, account.user_id)
    return login, {"Authorization": f"Bearer {create_access_token(user.id, user.role)[0]}"}


def _worker(env) -> AlertWorker:  # noqa: F811
    return AlertWorker(env.sm, env.cache, lambda: env.table, env.engine.clock)


async def _make(api, auth, login, price: str, **extra):
    return await api.post("/api/v1/alerts", headers=auth,
                          json={"symbol": "EURUSD", "price": price, "login": login, **extra})


async def test_direction_follows_the_price_and_bad_prices_are_refused(env, api):  # noqa: F811
    login, auth = await _user(env)  # the account's bid is 1.07995
    up = await _make(api, auth, login, "1.08500", note="  sell here  ")
    down = await _make(api, auth, login, "1.07500")
    assert (up.status_code, up.json()["direction"], up.json()["note"]) == (201, "ABOVE", "sell here")
    assert down.json()["direction"] == "BELOW"
    assert (await _make(api, auth, login, "1.07995")).json()["error"] == "ALREADY_THERE"
    assert (await _make(api, auth, login, "1.085001")).status_code == 422
    assert (await _make(api, auth, login, "0")).status_code == 422
    env.tick("EURUSD", "1.08000", "1.08002", QuoteStatus.STALE)
    assert (await _make(api, auth, login, "1.09000")).json()["error"] == "PRICE_UNAVAILABLE"
    assert (await api.get("/api/v1/alerts")).status_code == 401


async def test_nobody_sees_or_deletes_another_users_alert(env, api):  # noqa: F811
    login, auth = await _user(env)
    other_login, other = await _user(env)
    mine = (await _make(api, auth, login, "1.08500")).json()["id"]
    assert (await api.get("/api/v1/alerts", headers=other)).json() == []
    assert (await api.delete(f"/api/v1/alerts/{mine}", headers=other)).status_code == 404
    assert (await _make(api, other, login, "1.08500")).status_code == 404  # nor use their account
    assert (await api.delete(f"/api/v1/alerts/{mine}", headers=auth)).status_code == 204
    assert (await api.get("/api/v1/alerts", headers=auth)).json() == []


async def test_a_price_touched_for_a_moment_reaches_the_alert_once(env, api):  # noqa: F811
    worker = _worker(env)
    login, auth = await _user(env)
    await _make(api, auth, login, "1.08500")
    await _make(api, auth, login, "1.07000")
    await asyncio.sleep(1.2)  # past the clock margin
    env.tick("EURUSD", "1.08600", "1.08602")
    env.tick("EURUSD", "1.08000", "1.08002")  # back before the worker looks
    assert await worker.check() == 1
    env.tick("EURUSD", "1.08600", "1.08602")
    assert await worker.check() == 0
    rows = {a["price"]: a for a in (await api.get("/api/v1/alerts", headers=auth)).json()}
    assert (rows["1.08500"]["status"], rows["1.08500"]["triggered_price"]) == (AlertStatus.TRIGGERED, "1.08595")
    assert rows["1.07000"]["status"] == AlertStatus.ACTIVE
    notes = (await api.get("/api/v1/notifications", headers=auth)).json()
    assert [(n["kind"], n["title"]) for n in notes] == [("ALERT", "EURUSD reached 1.08500")]


async def test_prices_from_before_the_alert_never_count(env, api):  # noqa: F811
    worker = _worker(env)
    login, auth = await _user(env)
    env.tick("EURUSD", "1.08600", "1.08602")
    env.tick("EURUSD", "1.08000", "1.08002")
    await _make(api, auth, login, "1.08500")
    assert await worker.check() == 0


async def test_prices_are_kept_when_the_database_fails(env, api):  # noqa: F811
    worker = _worker(env)
    login, auth = await _user(env)
    await _make(api, auth, login, "1.08500")
    await asyncio.sleep(1.2)
    env.tick("EURUSD", "1.08600", "1.08602")
    env.tick("EURUSD", "1.08000", "1.08002")
    good, worker.sm = worker.sm, None  # any database failure
    with pytest.raises(TypeError):
        await worker.check()
    worker.sm = good
    assert await worker.check() == 1


async def test_notifications_tell_of_fills_and_automatic_closes_only(env, api):  # noqa: F811
    login, auth = await _user(env)
    _, other = await _user(env)
    market = await env.order(login, OrderType.BUY, "0.1", tp=D("1.08500"))
    await env.order(login, OrderType.BUY_LIMIT, "0.1", price=D("1.07500"))
    assert (await api.get("/api/v1/notifications", headers=auth)).json() == []  # the user's own click
    env.tick("EURUSD", "1.08600", "1.08602")
    await env.worker.process_symbol("EURUSD")
    env.tick("EURUSD", "1.07400", "1.07402")
    await env.worker.process_symbol("EURUSD")
    notes = (await api.get("/api/v1/notifications", headers=auth)).json()
    assert [n["kind"] for n in notes] == ["FILL", "CLOSE"]
    assert notes[0]["title"] == "Buy limit filled" and "at 1.07500" in notes[0]["text"]
    assert notes[1]["title"] == f"Take profit: position #{market.position_ticket}"
    assert (await api.get("/api/v1/notifications", headers=other)).json() == []
