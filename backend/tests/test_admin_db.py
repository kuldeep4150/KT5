"""Back-office rules against a real PostgreSQL."""

from __future__ import annotations

import os
import uuid
from decimal import Decimal

import fakeredis
import httpx
import pytest
from sqlalchemy import delete, select, text, update

from app.api.market import MarketServices
from app.main import create_app
from app.market.hub import MarketDataHub
from app.market.quote import QuoteStatus
from app.models import AccountGroup, ExposureLimit, Instrument, User
from app.models.enums import OrderType, UserRole
from tests.test_engine_db import BUY, env  # noqa: F401  (fixture)

DSN = os.environ.get("KT5_TEST_DATABASE_URL")
pytestmark = [pytest.mark.db, pytest.mark.skipif(not DSN, reason="KT5_TEST_DATABASE_URL not set")]
D = Decimal
A = "/api/v1/admin"


class Ctx:
    def __init__(self, e, c):
        self.env, self.c = e, c

    async def staff(self, role: UserRole = UserRole.ADMIN) -> tuple[str, dict]:
        email = f"adm-{uuid.uuid4().hex[:10]}@example.com"
        u = (await self.c.post("/api/v1/auth/register", json={"email": email, "password": "admin-test-pw-1",
                                                              "phone": "+919800000000", "full_name": "Staff"})).json()
        async with self.env.sm() as s, s.begin():
            await s.execute(update(User).where(User.id == uuid.UUID(u["id"])).values(role=role))
        t = (await self.c.post("/api/v1/auth/login", json={"email": email, "password": "admin-test-pw-1"})).json()
        return u["id"], {"Authorization": f"Bearer {t['access_token']}"}

    async def money(self, h, login, op, amount, rid=None, comment="test operation"):
        return await self.c.post(f"{A}/accounts/{login}/money", headers=h, json={
            "operation": op, "amount": amount, "comment": comment, "request_id": rid or uuid.uuid4().hex})


@pytest.fixture
async def ctx(env):  # noqa: F811
    market = MarketServices(cache=env.cache, pricing=lambda: env.table, prices=env.engine.prices,
                            hub=MarketDataHub(env.cache, lambda: env.table), default_group="STANDARD-USD",
                            rates=env.engine.rates, display_rates=env.engine.display_rates)
    app = create_app(market, sessionmaker=env.sm, redis=fakeredis.FakeAsyncRedis())
    async with env.sm() as s:  # snapshot shared reference data; restored afterwards
        cols = [c.name for c in Instrument.__table__.columns if c.name not in ("id", "created_at", "updated_at")]
        insts = [(i.id, {c: getattr(i, c) for c in cols}) for i in (await s.scalars(select(Instrument))).all()]
        gcols = ["default_leverage", "max_leverage", "margin_call_level", "stop_out_level", "commission_per_lot",
                 "negative_balance_protection", "forfeit_credit_on_stop_out"]
        groups = [(g.id, {c: getattr(g, c) for c in gcols}) for g in (await s.scalars(select(AccountGroup))).all()]
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        yield Ctx(env, c)
    async with env.sm() as s, s.begin():
        for iid, v in insts:
            await s.execute(update(Instrument).where(Instrument.id == iid).values(**v))
        for gid, v in groups:
            await s.execute(update(AccountGroup).where(AccountGroup.id == gid).values(**v))
        await s.execute(delete(ExposureLimit))


# ------------------------------------------------------------------ permissions
@pytest.mark.parametrize("role", [UserRole.CLIENT, UserRole.DEALER, UserRole.RISK_MANAGER])
async def test_only_admins_can_write(ctx, role):
    _, h = await ctx.staff(role)
    login = await ctx.env.account()
    reads = [f"{A}/overview", f"{A}/bridge", f"{A}/audit", f"{A}/instruments", f"{A}/groups", f"{A}/limits",
             f"{A}/accounts", f"{A}/accounts/{login}"]
    for url in reads:
        assert (await ctx.c.get(url, headers=h)).status_code == (403 if role == UserRole.CLIENT else 200), url
    assert (await ctx.money(h, login, "deposit", "10")).status_code == 403
    body = {"comment": "nope nope"}
    for method, url, payload in [
        ("post", f"{A}/accounts/{login}/positions/1/close", body),
        ("post", f"{A}/accounts/{login}/ledger/1/reverse", body),
        ("patch", f"{A}/instruments/1", {"spread_markup_points": 1}),
        ("patch", f"{A}/groups/1", {"stop_out_level": "10"}),
        ("put", f"{A}/groups/1/symbols/1", {}),
        ("put", f"{A}/limits", {"max_open_positions": 1}),
    ]:
        r = await getattr(ctx.c, method)(url, headers=h, json=payload)
        assert r.status_code == 403, (method, url, r.status_code)
    assert await ctx.env.balance(login) == D("10000.00")


async def test_anonymous_is_refused(ctx):
    assert (await ctx.c.get(f"{A}/overview")).status_code == 401


# ------------------------------------------------------------------ money
async def test_money_operations_post_once_and_are_audited(ctx):
    admin_id, h = await ctx.staff()
    login = await ctx.env.account(deposit="100")
    rid = uuid.uuid4().hex
    first = (await ctx.money(h, login, "deposit", "50.25", rid)).json()
    again = (await ctx.money(h, login, "deposit", "50.25", rid)).json()
    assert first["created"] and not again["created"] and again["entry_id"] == first["entry_id"]
    assert first["balance"] == "150.25"
    conflict = await ctx.money(h, login, "deposit", "99", rid)
    assert conflict.status_code == 409 and conflict.json()["error"] == "IDEMPOTENCY_CONFLICT"
    for op, amount, balance, credit in [("credit_in", "20", "150.25", "20.00"), ("credit_out", "5", "150.25", "15.00"),
                                        ("adjust_add", "1.75", "152.00", "15.00"),
                                        ("adjust_remove", "2", "150.00", "15.00"),
                                        ("withdraw", "150", "0.00", "15.00")]:
        r = await ctx.money(h, login, op, amount)
        assert r.status_code == 200, (op, r.text)
        assert (r.json()["balance"], r.json()["credit"]) == (balance, credit), op
    log = (await ctx.c.get(f"{A}/audit?entity_type=trading_account&entity_id={login}", headers=h)).json()
    log = [a for a in log if a["action"].startswith("money.")][::-1]  # oldest first
    actions = [a["action"] for a in log]
    assert actions == ["money.deposit", "money.credit_in", "money.credit_out", "money.adjust_add",
                       "money.adjust_remove", "money.withdraw"]  # one row each, none for the replay
    assert log[-1]["after"]["comment"] == "test operation" and log[-1]["actor"].startswith("adm-")


@pytest.mark.parametrize("amount,comment,rid", [("10.005", "ok comment", "r" * 12), ("-5", "ok comment", "r" * 12),
                                                ("0", "ok comment", "r" * 12), ("10", "  ", "r" * 12),
                                                ("10", "ok comment", "short")])
async def test_money_input_validation(ctx, amount, comment, rid):
    _, h = await ctx.staff()
    login = await ctx.env.account(deposit="100")
    r = await ctx.money(h, login, "deposit", amount, rid, comment)
    assert r.status_code == 422 and await ctx.env.balance(login) == D("100.00")


async def test_admin_cannot_touch_their_own_account(ctx):
    _, h = await ctx.staff(UserRole.SUPERADMIN)
    login = (await ctx.c.post("/api/v1/accounts", json={"account_type": "STANDARD"}, headers=h)).json()["login"]
    for r in [await ctx.money(h, login, "deposit", "1000000"),
              await ctx.c.post(f"{A}/accounts/{login}/ledger/1/reverse", headers=h, json={"comment": "mine"}),
              await ctx.c.post(f"{A}/accounts/{login}/positions/1/close", headers=h, json={"comment": "mine"}),
              await ctx.c.patch(f"{A}/accounts/{login}", headers=h, json={"leverage": 500})]:
        assert r.status_code == 403 and r.json()["error"] == "SELF_DEALING", r.text
    assert await ctx.env.balance(login) == 0
    assert (await ctx.c.get(f"{A}/accounts/{login}", headers=h)).json()["own_account"] is True


async def test_withdrawal_with_positions_needs_live_prices(ctx):
    _, h = await ctx.staff()
    login = await ctx.env.account(deposit="2000")
    await ctx.env.order(login, BUY, "1")
    ctx.env.tick("EURUSD", "1.08000", "1.08002", status=QuoteStatus.STALE)
    r = await ctx.money(h, login, "withdraw", "10")
    assert r.status_code == 409 and r.json()["error"] == "PRICE_UNAVAILABLE"
    ctx.env.tick("EURUSD", "1.08000", "1.08002")
    assert (await ctx.money(h, login, "withdraw", "1500")).json()["error"] == "INSUFFICIENT_FREE_MARGIN"
    assert (await ctx.money(h, login, "withdraw", "100")).status_code == 200


async def test_reversal_is_scoped_to_the_account(ctx):
    _, h = await ctx.staff()
    a, b = await ctx.env.account(deposit="0"), await ctx.env.account(deposit="0")
    entry = (await ctx.money(h, a, "deposit", "40")).json()["entry_id"]
    wrong = await ctx.c.post(f"{A}/accounts/{b}/ledger/{entry}/reverse", headers=h, json={"comment": "wrong acct"})
    assert wrong.status_code == 404
    ok = await ctx.c.post(f"{A}/accounts/{a}/ledger/{entry}/reverse", headers=h, json={"comment": "mistake"})
    assert ok.status_code == 200 and ok.json()["balance"] == "0.00"
    detail = (await ctx.c.get(f"{A}/accounts/{a}", headers=h)).json()
    assert [(x["type"], x["reversed"], x["reversible"]) for x in detail["ledger"]] == [
        ("REVERSAL", False, False), ("DEPOSIT", True, False)]


async def test_force_close_uses_the_market_and_records_why(ctx):
    _, h = await ctx.staff()
    login = await ctx.env.account()
    r = await ctx.env.order(login, BUY, "1")
    out = await ctx.c.post(f"{A}/accounts/{login}/positions/{r.position_ticket}/close", headers=h,
                           json={"comment": "client request by phone"})
    assert out.status_code == 200 and D(out.json()["price"]) == D("1.07995")
    async with ctx.env.sm() as s:
        reason = (await s.execute(text("SELECT close_reason FROM positions WHERE ticket=:t"),
                                  {"t": r.position_ticket})).scalar()
    assert reason == "ADMIN"
    other = await ctx.env.account()
    r2 = await ctx.env.order(login, BUY, "0.1")
    miss = await ctx.c.post(f"{A}/accounts/{other}/positions/{r2.position_ticket}/close", headers=h,
                            json={"comment": "wrong account"})
    assert miss.status_code == 404


async def test_account_search_is_literal(ctx):
    _, h = await ctx.staff(UserRole.DEALER)
    login = await ctx.env.account()
    assert [a["login"] for a in (await ctx.c.get(f"{A}/accounts?q={login}", headers=h)).json()] == [login]
    assert (await ctx.c.get(f"{A}/accounts", params={"q": "%"}, headers=h)).json() == []


# ------------------------------------------------------------------ settings
async def _iid(ctx, symbol: str) -> int:
    async with ctx.env.sm() as s:
        return (await s.execute(text("SELECT id FROM instruments WHERE symbol=:s"), {"s": symbol})).scalar()


async def test_symbol_settings_validate_and_audit(ctx):
    _, h = await ctx.staff()
    iid = await _iid(ctx, "NZDUSD")
    url = f"{A}/instruments/{iid}"
    ok = await ctx.c.patch(url, headers=h, json={"spread_markup_points": 12, "swap_long": "-3.5"})
    assert ok.status_code == 200 and (ok.json()["spread_markup_points"], ok.json()["swap_long"]) == (12, "-3.5")
    log = (await ctx.c.get(f"{A}/audit?entity_type=instrument&entity_id=NZDUSD", headers=h)).json()[0]
    assert log["before"]["spread_markup_points"] == 0 and log["after"]["spread_markup_points"] == 12
    for bad in [{"spread_markup_points": 999999}, {"spread_markup_points": -1}, {"digits": 2},
                {"contract_size": "1"}, {"volume_max": "0.001"}, {"volume_step": "0.07"},
                {"spread_markup_points": None}, {}, {"source_symbol": "EURUSD"}]:
        r = await ctx.c.patch(url, headers=h, json=bad)
        assert r.status_code in (409, 422), (bad, r.status_code, r.text)


async def test_symbol_in_use_cannot_be_deactivated(ctx):
    _, h = await ctx.staff()
    login = await ctx.env.account()
    await ctx.env.order(login, BUY, "1")
    await ctx.env.order(login, OrderType.BUY_LIMIT, "1", price=D("1.07000"))
    url = f"{A}/instruments/{await _iid(ctx, 'EURUSD')}"
    r = await ctx.c.patch(url, headers=h, json={"is_active": False})
    assert r.status_code == 409 and r.json()["error"] == "SYMBOL_IN_USE"
    assert (await ctx.c.patch(url, headers=h, json={"trade_mode": "CLOSE_ONLY"})).status_code == 200


async def test_group_conditions_validated(ctx):
    _, h = await ctx.staff()
    gid = ctx.env.gids["CENT-USC"]
    url = f"{A}/groups/{gid}"
    for bad in [{"stop_out_level": "100"}, {"margin_call_level": "40"}, {"default_leverage": 600},
                {"max_leverage": 50}, {"currency": "USD"}]:
        assert (await ctx.c.patch(url, headers=h, json=bad)).status_code == 422, bad
    ok = await ctx.c.patch(url, headers=h, json={"stop_out_level": "30", "commission_per_lot": "2.50"})
    assert ok.status_code == 200 and ok.json()["stop_out_level"] == "30"


async def test_group_override_set_and_removed(ctx):
    _, h = await ctx.staff()
    gid, iid = ctx.env.gids["CENT-USC"], await _iid(ctx, "AUDUSD")
    url = f"{A}/groups/{gid}/symbols/{iid}"
    r = await ctx.c.put(url, headers=h, json={"enabled": False, "spread_markup_points": 5})
    assert r.status_code == 200 and r.json()["enabled"] is False and r.json()["commission_per_lot"] is None
    group = next(g for g in (await ctx.c.get(f"{A}/groups", headers=h)).json() if g["id"] == gid)
    assert [o["symbol"] for o in group["overrides"]] == ["AUDUSD"]
    assert (await ctx.c.delete(url, headers=h)).status_code == 204
    assert (await ctx.c.delete(url, headers=h)).status_code == 404


async def test_limits_upsert_one_row_per_scope_and_are_enforced(ctx):
    _, h = await ctx.staff()
    a = await ctx.c.put(f"{A}/limits", headers=h, json={"max_position_lots": "5"})
    b = await ctx.c.put(f"{A}/limits", headers=h, json={"max_position_lots": "0.5"})
    assert a.status_code == b.status_code == 200 and a.json()["id"] == b.json()["id"]
    login = await ctx.env.account()
    from app.core.errors import ApiError

    with pytest.raises(ApiError, match="EXPOSURE_LIMIT"):
        await ctx.env.order(login, BUY, "1")
    assert (await ctx.c.put(f"{A}/limits", headers=h, json={})).status_code == 422
    assert (await ctx.c.put(f"{A}/limits", headers=h,
                            json={"group_id": 999999, "max_open_positions": 1})).status_code == 409
    assert (await ctx.c.delete(f"{A}/limits/{a.json()['id']}", headers=h)).status_code == 204
    await ctx.env.order(login, BUY, "1")


# ------------------------------------------------------------------ system views
async def test_overview_and_bridge_health(ctx):
    _, h = await ctx.staff(UserRole.RISK_MANAGER)
    await ctx.env.account()
    o = (await ctx.c.get(f"{A}/overview", headers=h)).json()
    assert o["ledger_drift"] == 0 and o["accounts"] >= 1
    assert {x["currency"] for x in o["house"]} == {"USD", "USC"}
    async with ctx.env.sm() as s, s.begin():
        name = f"stale-{uuid.uuid4().hex[:6]}"
        await s.execute(text(
            "INSERT INTO bridge_sources (name, api_key_hash, status, last_heartbeat_at) "
            "VALUES (:n, 'x', 'CONNECTED', now() - interval '1 hour')"), {"n": name})
    b = (await ctx.c.get(f"{A}/bridge", headers=h)).json()
    src = next(x for x in b["sources"] if x["name"] == name)
    assert src["health"] == "NOT_RESPONDING"  # a crashed gateway leaves CONNECTED in the database
    eur = next(q for q in b["quotes"] if q["symbol"] == "EURUSD")
    assert eur["status"] == "OK" and b["feed_connected"]
    assert "api_key_hash" not in str(b)
