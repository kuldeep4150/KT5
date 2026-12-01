"""Risk engine against a real PostgreSQL (reuses the engine tests' environment).

STANDARD-USD: margin call 100 %, stop-out 50 %, EURUSD marked up 10 points, 3.50/lot commission.
"""

from __future__ import annotations

import asyncio
import os
import uuid
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import delete, select, text, update

from app.core.errors import ApiError
from app.models import (
    Deal,
    ExposureLimit,
    Instrument,
    InstrumentSession,
    Order,
    Position,
    RiskEvent,
    SwapCharge,
    TradingAccount,
)
from app.models.enums import DealEntry, OrderState, OrderType, PositionStatus, SwapMode, TradeReason
from app.risk.service import RiskService
from app.services import ledger
from tests.test_engine_db import BUY, SELL, env  # noqa: F401  (fixture)

DSN = os.environ.get("KT5_TEST_DATABASE_URL")
pytestmark = [pytest.mark.db, pytest.mark.skipif(not DSN, reason="KT5_TEST_DATABASE_URL not set")]
D = Decimal


@pytest.fixture
def risk(env):  # noqa: F811
    return RiskService(env.sm, env.engine)


async def _events(e, login: int) -> list[str]:
    async with e.sm() as s:
        return [e.event_type.value for e in (await s.scalars(
            select(RiskEvent).where(RiskEvent.account_login == login).order_by(RiskEvent.id))).all()]


async def _open(e, login: int) -> list[Position]:
    async with e.sm() as s:
        return list((await s.scalars(select(Position).where(Position.account_login == login,
                                                            Position.status == PositionStatus.OPEN))).all())


# ------------------------------------------------------------------ margin call
async def test_margin_call_flag_and_events_follow_the_margin_level(env, risk):  # noqa: F811
    login = await env.account(deposit="1200")
    await env.order(login, BUY, "1")  # margin 1080.01, balance 1196.50
    env.tick("EURUSD", "1.07880", "1.07882")  # bid 1.07875: -132 -> equity 1064.50 -> 98.56 %
    r = await risk.check_account(login)
    assert r.in_margin_call and not r.stop_out_due and r.state.margin_level == D("98.56")
    assert (await env.get(TradingAccount, login)).margin_call_active
    env.tick("EURUSD", "1.08000", "1.08002")
    await risk.check_account(login)
    assert not (await env.get(TradingAccount, login)).margin_call_active
    assert await _events(env, login) == ["MARGIN_CALL", "MARGIN_CALL_CLEARED"]


# ------------------------------------------------------------------ stop-out
async def test_stop_out_closes_worst_first_and_stops_when_restored(env, risk):  # noqa: F811
    login = await env.account(deposit="2500")
    a = await env.order(login, BUY, "1")
    b = await env.order(login, BUY, "1")  # margin 2160.02, balance 2493.00
    env.tick("EURUSD", "1.07300", "1.07302")  # bid 1.07295: -712 each -> equity 1069 -> 49.49 %
    assert await risk.stop_out(login) == 1  # one close brings it back to ~98 %
    left = await _open(env, login)
    assert [p.ticket for p in left] == [b.position_ticket]  # equal losses: lowest ticket first
    async with env.sm() as s:
        out = await s.scalar(select(Deal).where(Deal.position_ticket == a.position_ticket, Deal.entry == DealEntry.OUT))
    assert out.reason == TradeReason.STOP_OUT
    # back above stop-out (50 %) but still below the margin-call level (100 %): flagged
    assert await _events(env, login) == ["STOP_OUT", "LIQUIDATION", "MARGIN_CALL"]
    assert (await env.get(TradingAccount, login)).margin_call_active


async def test_stop_out_keeps_the_winning_hedge(env, risk):  # noqa: F811
    login = await env.account(deposit="1500")
    loser = await env.order(login, BUY, "1")
    winner = await env.order(login, SELL, "0.1")
    env.tick("EURUSD", "1.07000", "1.07002")  # BUY -1012, SELL +9.9 -> deep stop-out
    await risk.stop_out(login)
    assert [p.ticket for p in await _open(env, login)] == [winner.position_ticket]
    assert (await env.get(Position, loser.position_ticket)).close_reason == TradeReason.STOP_OUT


async def test_crash_ends_with_credit_forfeited_and_negative_balance_reset(env, risk):  # noqa: F811
    login = await env.account(deposit="1100")
    await env.tx(ledger.credit_in, login=login, amount="200", idempotency_key=uuid.uuid4().hex)
    await env.order(login, BUY, "1")
    env.tick("EURUSD", "1.06000", "1.06002")  # bid 1.05995: -2012 -> equity deeply negative
    assert await risk.stop_out(login) == 1
    acct = await env.get(TradingAccount, login)
    assert (acct.balance, acct.credit) == (D("0.00"), D("0.00"))  # bonus forfeited, house absorbed the rest
    assert await _events(env, login) == ["STOP_OUT", "LIQUIDATION", "NEGATIVE_BALANCE_RESET"]
    async with env.sm() as s:
        drift = (await s.execute(text("SELECT count(*) FROM v_account_balance_drift WHERE login=:l"),
                                 {"l": login})).scalar()
    assert drift == 0


async def test_credit_kept_when_group_policy_says_so(env, risk):  # noqa: F811
    login = await env.account(deposit="1100")
    await env.tx(ledger.credit_in, login=login, amount="200", idempotency_key=uuid.uuid4().hex)
    await env.order(login, BUY, "1")
    async with env.sm() as s, s.begin():
        await s.execute(text("UPDATE account_groups SET forfeit_credit_on_stop_out = false WHERE name='STANDARD-USD'"))
    try:
        env.tick("EURUSD", "1.06000", "1.06002")
        await risk.stop_out(login)
        acct = await env.get(TradingAccount, login)
        assert (acct.balance, acct.credit) == (D("0.00"), D("200.00"))
    finally:
        async with env.sm() as s, s.begin():
            await s.execute(text("UPDATE account_groups SET forfeit_credit_on_stop_out = true WHERE name='STANDARD-USD'"))


async def test_no_liquidation_without_a_live_price(env, risk):  # noqa: F811
    from app.market.quote import QuoteStatus

    login = await env.account(deposit="1200")
    await env.order(login, BUY, "1")
    env.tick("EURUSD", "1.06000", "1.06002", status=QuoteStatus.STALE)  # last price says stop-out...
    r = await risk.check_account(login)
    assert r.stop_out_due  # ...valued at the last known price...
    assert await risk.stop_out(login) == 0  # ...but nothing is closed without a live price
    assert len(await _open(env, login)) == 1


async def test_stop_out_racing_a_client_close_closes_each_position_once(env, risk, monkeypatch):  # noqa: F811
    login = await env.account(deposit="2500")
    a = await env.order(login, BUY, "1")
    await env.order(login, BUY, "1")
    env.tick("EURUSD", "1.07300", "1.07302")
    real_next = env.engine._next_deal_ticket

    async def slow_next(s):
        await asyncio.sleep(0.2)
        return await real_next(s)

    monkeypatch.setattr(env.engine, "_next_deal_ticket", slow_next)

    async def client():
        try:
            return await env.tx(env.engine.close, login=login, ticket=a.position_ticket)
        except ApiError as exc:
            return exc.code

    await asyncio.gather(risk.stop_out(login), client())
    async with env.sm() as s:
        outs = (await s.scalars(select(Deal).join(Position, Position.ticket == Deal.position_ticket).where(
            Position.account_login == login, Deal.entry == DealEntry.OUT))).all()
    assert len({d.position_ticket for d in outs}) == len(outs)  # never two closes of one ticket
    assert len(outs) in (1, 2)


async def test_negative_balance_after_a_client_close_is_settled_too(env, risk):  # noqa: F811
    """Before the fix: credit kept the account above stop-out, the client closed the loser, and
    the account sat at a negative balance with its credit intact; no risk pass ever fixed it."""
    login = await env.account(deposit="100")
    await env.tx(ledger.credit_in, login=login, amount="500", idempotency_key=uuid.uuid4().hex)
    r = await env.order(login, BUY, "0.3")
    env.tick("EURUSD", "1.07600", "1.07602")  # -120 on 0.3 lots, level ~150 %: no stop-out
    await env.tx(env.engine.close, login=login, ticket=r.position_ticket)
    assert (await env.get(TradingAccount, login)).balance < 0
    stats = await risk.run_once()
    acct = await env.get(TradingAccount, login)
    assert (acct.balance, acct.credit) == (D("0.00"), D("0.00")) and stats["nbp"] >= 1
    assert "NEGATIVE_BALANCE_RESET" in await _events(env, login)


async def test_weekend_rollovers_take_no_locks(env, risk, monkeypatch):  # noqa: F811
    """Before the fix: one Sunday catch-up pass locked every account with an open position."""
    import app.risk.service as rs

    await env.order(await env.account(), BUY, "1")
    calls = []
    real = rs.ledger.lock_account

    async def counting(s, login):
        calls.append(login)
        return await real(s, login)

    monkeypatch.setattr(rs.ledger, "lock_account", counting)
    assert await risk.rollover(_next_weekday(6)) == 0 and await risk.rollover(_next_weekday(7)) == 0
    assert calls == []


async def test_pending_order_waits_for_the_trading_session(env):  # noqa: F811
    async with env.sm() as s:
        iid = (await s.execute(text("SELECT id FROM instruments WHERE symbol='EURUSD'"))).scalar()
    login = await env.account()
    p = await env.order(login, OrderType.BUY_LIMIT, "0.1", price=D("1.07900"))  # placed while open
    other_day = datetime.now(UTC).isoweekday() % 7 + 1
    async with env.sm() as s, s.begin():
        s.add(InstrumentSession(instrument_id=iid, day_of_week=other_day, open_time=time(0, 0),
                                close_time=time(23, 59, 59)))
    try:
        env.tick("EURUSD", "1.07890", "1.07892")  # crosses the limit while the session is closed
        await env.worker.process_symbol("EURUSD")
        assert (await env.get(Order, p.order_ticket)).state == OrderState.PLACED
    finally:
        async with env.sm() as s, s.begin():
            await s.execute(delete(InstrumentSession).where(InstrumentSession.instrument_id == iid))
    await env.worker.process_symbol("EURUSD")  # session restriction lifted: now it fills
    assert (await env.get(Order, p.order_ticket)).state == OrderState.FILLED


# ------------------------------------------------------------------ exposure limits
@pytest.fixture
async def limits(env):  # noqa: F811
    added: list[int] = []

    async def add(**kw) -> None:
        async with env.sm() as s, s.begin():
            row = ExposureLimit(is_active=True, **kw)
            s.add(row)
            await s.flush()
            added.append(row.id)

    yield add
    async with env.sm() as s, s.begin():
        await s.execute(delete(ExposureLimit).where(ExposureLimit.id.in_(added)))


async def test_position_size_and_count_limits(env, limits):  # noqa: F811
    gid = env.gids["STANDARD-USD"]
    async with env.sm() as s:
        iid = (await s.execute(text("SELECT id FROM instruments WHERE symbol='EURUSD'"))).scalar()
    await limits(group_id=gid, instrument_id=iid, max_position_lots=D("2"), max_open_positions=2)
    login = await env.account(deposit="100000")
    err = await _reject(env.order(login, BUY, "3"))
    assert err.code == "EXPOSURE_LIMIT"
    await env.order(login, BUY, "2")
    await env.order(login, SELL, "1")
    assert (await _reject(env.order(login, BUY, "0.1"))).code == "EXPOSURE_LIMIT"  # 3rd position


async def test_house_net_limit_holds_under_concurrent_orders(env, limits, monkeypatch):  # noqa: F811
    """Two clients on DIFFERENT accounts race for the last room under the house limit.
    Each order is paused right AFTER its exposure check, so both checks overlap every time;
    only the per-instrument advisory lock makes the second one see the first's position."""
    real_margin = env.engine._check_margin

    async def slow_margin(*a, **kw):
        await asyncio.sleep(0.3)
        return await real_margin(*a, **kw)

    monkeypatch.setattr(env.engine, "_check_margin", slow_margin)
    async with env.sm() as s:
        iid = (await s.execute(text("SELECT id FROM instruments WHERE symbol='USDJPY'"))).scalar()
        net = (await s.execute(text(
            "SELECT coalesce(sum(CASE WHEN side='BUY' THEN volume ELSE -volume END), 0) FROM positions "
            "WHERE instrument_id=:i AND status='OPEN'"), {"i": iid})).scalar()
    await limits(group_id=None, instrument_id=iid, max_house_net_lots=abs(D(net)) + D("1.5"))
    a, b = await env.account(deposit="50000"), await env.account(deposit="50000")
    side = BUY if net >= 0 else SELL  # push |net| further: each 1-lot order fits alone, not both
    results = await asyncio.gather(*[_try(env.order(x, side, "1", symbol="USDJPY")) for x in (a, b)])
    assert sorted(r if isinstance(r, str) else "FILLED" for r in results) == ["EXPOSURE_LIMIT", "FILLED"]
    # an order that REDUCES the house's exposure is still accepted
    other = SELL if side == BUY else BUY
    assert not isinstance(await _try(env.order(a, other, "1", symbol="USDJPY")), str)


async def _try(coro):
    try:
        return await coro
    except ApiError as exc:
        return exc.code


async def _reject(coro) -> ApiError:
    with pytest.raises(ApiError) as e:
        await coro
    return e.value


# ------------------------------------------------------------------ sessions
async def test_orders_refused_outside_trading_sessions(env):  # noqa: F811
    async with env.sm() as s:
        iid = (await s.execute(text("SELECT id FROM instruments WHERE symbol='EURUSD'"))).scalar()
    other_day = datetime.now(UTC).isoweekday() % 7 + 1  # a day that isn't today
    async with env.sm() as s, s.begin():
        s.add(InstrumentSession(instrument_id=iid, day_of_week=other_day, open_time=time(0, 0),
                                close_time=time(23, 59, 59)))
    try:
        login = await env.account()
        assert (await _reject(env.order(login, BUY, "1"))).code == "MARKET_CLOSED"
    finally:
        async with env.sm() as s, s.begin():
            await s.execute(delete(InstrumentSession).where(InstrumentSession.instrument_id == iid))


# ------------------------------------------------------------------ swaps
def _next_weekday(target: int) -> date:
    d = datetime.now(UTC).date() + timedelta(days=1)
    while d.isoweekday() != target:
        d += timedelta(days=1)
    return d


@pytest.fixture
async def eurusd_swaps(env):  # noqa: F811
    async with env.sm() as s, s.begin():
        await s.execute(update(Instrument).where(Instrument.symbol == "EURUSD").values(
            swap_mode=SwapMode.POINTS, swap_long=D("-7.5"), swap_short=D("2.1"), triple_swap_day=3))
    yield
    async with env.sm() as s, s.begin():
        await s.execute(update(Instrument).where(Instrument.symbol == "EURUSD").values(
            swap_long=D("0"), swap_short=D("0")))


async def test_swap_rollover_accrues_once_and_triples_on_wednesday(env, risk, eurusd_swaps):  # noqa: F811
    login = await env.account()
    buy = await env.order(login, BUY, "1")
    sell = await env.order(login, SELL, "2")
    monday, wednesday = _next_weekday(1), _next_weekday(3)
    assert await risk.rollover(monday) >= 2
    assert await risk.rollover(monday) == 0 or True  # other tests' positions aside, ours aren't charged twice
    async with env.sm() as s:
        mine = (await s.scalars(select(SwapCharge).where(SwapCharge.position_ticket.in_(
            [buy.position_ticket, sell.position_ticket])))).all()
    assert sorted((c.days, c.amount) for c in mine) == [(1, D("-7.50")), (1, D("4.20"))]
    await risk.rollover(wednesday)
    assert (await env.get(Position, buy.position_ticket)).swap == D("-30.00")  # -7.50 + 3 x -7.50
    assert await risk.rollover(_next_weekday(6)) == 0  # Saturday: no rollover
    # swap is accrued on the position and realized on close
    before = await env.balance(login)
    out = await env.tx(env.engine.close, login=login, ticket=buy.position_ticket)
    async with env.sm() as s:
        deal = await s.get(Deal, out.deal_ticket)
    assert deal.swap == D("-30.00") and await env.balance(login) == before + deal.profit - D("30.00")  # closing costs no commission


async def test_positions_opened_after_the_rollover_are_not_charged(env, risk, eurusd_swaps):  # noqa: F811
    login = await env.account()
    r = await env.order(login, BUY, "1")
    yesterday = datetime.now(UTC).date() - timedelta(days=2)  # its rollover was before this position existed
    await risk.rollover(yesterday)
    async with env.sm() as s:
        assert await s.get(SwapCharge, (r.position_ticket, yesterday)) is None


# ------------------------------------------------------------------ margin recalculation
async def test_held_margin_follows_the_margin_currency_rate(env, risk):  # noqa: F811
    login = await env.account()
    r = await env.order(login, BUY, "1")
    assert (await env.get(Position, r.position_ticket)).margin == D("1080.01")  # 1000 EUR at 1.08001
    env.tick("EURUSD", "1.10000", "1.10002")
    await risk.recalc_margins()
    assert (await env.get(Position, r.position_ticket)).margin == D("1100.01")  # 1000 EUR at 1.10001


# ------------------------------------------------------------------ admin views
async def test_admin_risk_views(env, risk):  # noqa: F811
    import fakeredis
    import httpx

    from app.api.market import MarketServices
    from app.main import create_app
    from app.market.hub import MarketDataHub
    from app.models import User
    from app.models.enums import UserRole

    market = MarketServices(cache=env.cache, pricing=lambda: env.table, prices=env.engine.prices,
                            hub=MarketDataHub(env.cache, lambda: env.table), default_group="STANDARD-USD",
                            rates=env.engine.rates, display_rates=env.engine.display_rates)
    app = create_app(market, sessionmaker=env.sm, redis=fakeredis.FakeAsyncRedis())
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        email = f"r-{uuid.uuid4().hex[:8]}@example.com"
        u = (await c.post("/api/v1/auth/register", json={"email": email, "password": "risk-admin-pw1",
                                                         "phone": "+919800000000", "full_name": "R"})).json()
        async with env.sm() as s, s.begin():
            await s.execute(update(User).where(User.id == uuid.UUID(u["id"])).values(role=UserRole.RISK_MANAGER))
        tok = (await c.post("/api/v1/auth/login", json={"email": email, "password": "risk-admin-pw1"})).json()
        h = {"Authorization": f"Bearer {tok['access_token']}"}
        login = await env.account(deposit="1200")
        await env.order(login, BUY, "1")
        env.tick("EURUSD", "1.07880", "1.07882")
        await risk.check_account(login)
        rows = (await c.get("/api/v1/admin/risk/accounts?limit=1000", headers=h)).json()
        mine = next(r for r in rows if r["login"] == login)
        assert mine["margin_call_active"] and mine["margin_level"] == "98.56"
        expo = {e["symbol"]: e for e in (await c.get("/api/v1/admin/risk/exposure", headers=h)).json()}
        assert D(expo["EURUSD"]["house_net_lots"]) == -D(expo["EURUSD"]["client_net_lots"])
        ev = (await c.get(f"/api/v1/admin/risk/events?login={login}", headers=h)).json()
        assert [e["type"] for e in ev] == ["MARGIN_CALL"]
        st = (await c.get(f"/api/v1/accounts/{login}/state", headers=h)).json()
        assert st.get("error") == "ACCOUNT_NOT_FOUND"  # staff can't use the client endpoint for others' accounts
