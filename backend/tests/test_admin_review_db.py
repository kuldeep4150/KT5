"""Regression tests from the Phase I review, on real PostgreSQL."""

from __future__ import annotations

import asyncio
import os
from decimal import Decimal

import pytest
from sqlalchemy import select, text, update

from app.core.errors import ApiError
from app.market.pricing import SymbolPricing
from app.models import Order, Position, TradingAccount, User
from app.models.enums import OrderState, OrderType, PositionStatus, UserRole, UserStatus
from tests.test_admin_db import A, _iid, ctx  # noqa: F401  (fixture)
from tests.test_engine_db import BUY, env  # noqa: F401  (fixture)

DSN = os.environ.get("KT5_TEST_DATABASE_URL")
pytestmark = [pytest.mark.db, pytest.mark.skipif(not DSN, reason="KT5_TEST_DATABASE_URL not set")]
D = Decimal


async def test_symbol_cannot_be_deactivated_under_an_order_in_flight(ctx, monkeypatch):  # noqa: F811
    """The order has read the symbol as active but not committed when the admin switches it off:
    the position must never end up in an inactive symbol (it could not be priced or closed)."""
    _, h = await ctx.staff()
    e = ctx.env
    iid = await _iid(ctx, "NZDUSD")
    gid = e.gids["STANDARD-USD"]
    e.table._by_group[gid]["NZDUSD"] = SymbolPricing(iid, "NZDUSD", "NZDUSD", 5, 0, 0, 3000)
    e.tick("NZDUSD", "0.59500", "0.59510")
    login = await e.account()
    real = e.engine._check_margin

    async def slow(*a, **kw):
        await asyncio.sleep(0.5)
        return await real(*a, **kw)

    monkeypatch.setattr(e.engine, "_check_margin", slow)

    async def order():
        try:
            return await e.order(login, BUY, "0.1", symbol="NZDUSD")
        except ApiError as exc:
            return exc.code

    async def deactivate():
        await asyncio.sleep(0.2)
        return await ctx.c.patch(f"{A}/instruments/{iid}", headers=h, json={"is_active": False})

    result, patched = await asyncio.gather(order(), deactivate())
    async with e.sm() as s:
        held = (await s.scalars(select(Position).where(Position.account_login == login,
                                                       Position.status == PositionStatus.OPEN))).all()
        active = (await s.execute(text("SELECT is_active FROM instruments WHERE id=:i"), {"i": iid})).scalar()
    try:
        assert not (held and not active), f"position stranded in an inactive symbol: {result} / {patched.text}"
    finally:
        if held:
            async with e.sm() as s, s.begin():
                await s.execute(text("UPDATE instruments SET is_active = true WHERE id=:i"), {"i": iid})
            await e.tx(e.engine.close, login=login, ticket=held[0].ticket)


@pytest.mark.parametrize("status", [UserStatus.SUSPENDED, UserStatus.CLOSED])
async def test_a_suspended_clients_pending_order_does_not_open_a_position(env, status):  # noqa: F811
    login = await env.account()
    p = await env.order(login, OrderType.BUY_LIMIT, "0.1", price=D("1.07900"))
    held = await env.order(login, BUY, "0.1", sl=D("1.07000"))
    async with env.sm() as s, s.begin():
        uid = (await s.get(TradingAccount, login)).user_id
        await s.execute(update(User).where(User.id == uid).values(status=status))
    env.tick("EURUSD", "1.07890", "1.07892")
    await env.worker.process_symbol("EURUSD")
    assert (await env.get(Order, p.order_ticket)).state == OrderState.REJECTED
    env.tick("EURUSD", "1.06900", "1.06902")  # protection still works for the open position
    await env.worker.process_symbol("EURUSD")
    assert (await env.get(Position, held.position_ticket)).status == PositionStatus.CLOSED


async def test_admin_cannot_approve_their_own_kyc(ctx):  # noqa: F811
    admin_id, h = await ctx.staff(UserRole.SUPERADMIN)
    r = await ctx.c.patch(f"{A}/users/{admin_id}", headers=h, json={"kyc_status": "APPROVED"})
    assert r.status_code == 403


async def test_account_with_money_or_trades_cannot_be_closed(ctx):  # noqa: F811
    _, h = await ctx.staff()
    e = ctx.env
    funded = await e.account(deposit="50")
    r = await ctx.c.patch(f"{A}/accounts/{funded}", headers=h, json={"status": "CLOSED"})
    assert r.status_code == 409 and r.json()["error"] == "ACCOUNT_NOT_EMPTY"
    pending = await e.account(deposit="2000")
    await e.order(pending, OrderType.BUY_LIMIT, "0.1", price=D("1.07000"))
    await ctx.money(h, pending, "withdraw", "2000")
    r = await ctx.c.patch(f"{A}/accounts/{pending}", headers=h, json={"status": "CLOSED"})
    assert r.status_code == 409 and r.json()["error"] == "ACCOUNT_NOT_EMPTY"
    empty = await e.account(deposit="0")
    assert (await ctx.c.patch(f"{A}/accounts/{empty}", headers=h, json={"status": "CLOSED"})).status_code == 200


@pytest.mark.parametrize("op", ["deposit", "credit_in", "adjust_add"])
async def test_no_money_into_a_closed_account(ctx, op):  # noqa: F811
    _, h = await ctx.staff()
    login = await ctx.env.account(deposit="0")
    await ctx.c.patch(f"{A}/accounts/{login}", headers=h, json={"status": "CLOSED"})
    r = await ctx.money(h, login, op, "10")
    assert r.status_code == 409 and r.json()["error"] == "ACCOUNT_CLOSED"
    assert await ctx.env.balance(login) == 0


async def test_no_reversal_into_a_closed_account(ctx):  # noqa: F811
    """Reversing a withdrawal would put money back into an account that was closed empty."""
    _, h = await ctx.staff()
    login = await ctx.env.account(deposit="50")
    out = (await ctx.money(h, login, "withdraw", "50")).json()
    assert (await ctx.c.patch(f"{A}/accounts/{login}", headers=h, json={"status": "CLOSED"})).status_code == 200
    r = await ctx.c.post(f"{A}/accounts/{login}/ledger/{out['entry_id']}/reverse", headers=h,
                         json={"comment": "review test"})
    assert r.status_code == 409 and r.json()["error"] == "ACCOUNT_CLOSED"
    assert await ctx.env.balance(login) == 0


async def test_retry_of_a_deposit_after_closure_is_still_answered(ctx):  # noqa: F811
    """A true replay posts nothing, so it must report the original result, not an error."""
    _, h = await ctx.staff()
    login = await ctx.env.account(deposit="0")
    rid = f"replay-{login}"
    first = await ctx.money(h, login, "deposit", "10", rid)
    await ctx.money(h, login, "withdraw", "10")
    assert (await ctx.c.patch(f"{A}/accounts/{login}", headers=h, json={"status": "CLOSED"})).status_code == 200
    again = await ctx.money(h, login, "deposit", "10", rid)
    assert again.status_code == 200 and not again.json()["created"]
    assert again.json()["entry_id"] == first.json()["entry_id"]
