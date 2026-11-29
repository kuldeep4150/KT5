"""One lot on a cent account is 0.01 of a standard lot (1,000 units of EURUSD, not 100,000).

STANDARD-USD: EURUSD marked up 10 points (ask 1.08007), 3.50/lot commission. CENT-USC trades raw (ask 1.08002).
"""

from __future__ import annotations

import importlib.util
import os
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import delete, select, text, update
from sqlalchemy.exc import DBAPIError

from app.core.errors import ApiError
from app.models import AccountGroup, ExposureLimit, Instrument, Position, SwapCharge, TradingAccount
from app.models.enums import AccountType, OrderType, SwapMode
from app.risk.service import RiskService
from app.services.account_state import compute
from tests.test_admin_db import A, ctx  # noqa: F401  (fixture)
from tests.test_engine_db import BUY, env  # noqa: F401  (fixture)

DSN = os.environ.get("KT5_TEST_DATABASE_URL")
pytestmark = [pytest.mark.db, pytest.mark.skipif(not DSN, reason="KT5_TEST_DATABASE_URL not set")]
D = Decimal
MIGRATION = Path(__file__).resolve().parents[1] / "alembic" / "versions" / "0005_cent_lot_size.py"


async def _close_all(e, login: int) -> None:
    async with e.sm() as s:
        tickets = (await s.scalars(text("SELECT ticket FROM positions WHERE account_login = :l AND status = 'OPEN'")
                                   .bindparams(l=login))).all()
    for t in tickets:
        await e.tx(e.engine.close, login=login, ticket=t)


async def test_seeded_groups_have_the_agreed_lot_sizes(env):  # noqa: F811
    async with env.sm() as s:
        rows = dict((await s.execute(select(AccountGroup.name, AccountGroup.lot_multiplier))).all())
    assert rows["STANDARD-USD"] == 1 and rows["CENT-USC"] == D("0.01")


async def test_one_cent_lot_trades_like_a_hundredth_of_a_standard_lot(env):  # noqa: F811
    cent = await env.account(AccountType.CENT, deposit="200")  # 20,000 USC
    std = await env.account(deposit="200")
    c = await env.order(cent, BUY, "1")
    s_ = await env.order(std, BUY, "0.01")
    cp, sp = await env.get(Position, c.position_ticket), await env.get(Position, s_.position_ticket)
    assert cp.margin == D("1080.01")  # 10 EUR = 10.8001 USD, in cents
    assert sp.margin == D("10.80")
    env.tick("EURUSD", "1.08102", "1.08104")
    async with env.sm() as s:
        acct = await s.get(TradingAccount, cent)
        state = await compute(s, acct, lambda sym: (D("1.08102"), D("1.08104")), env.engine.rates)
    assert state.floating == D("100.00")  # 0.001 * 1,000 EUR = 1 USD
    assert (await env.tx(env.engine.close, login=cent, ticket=c.position_ticket)).profit == D("100.00")
    out = await env.tx(env.engine.close, login=std, ticket=s_.position_ticket)
    assert out.profit == D("0.90")  # the same 0.01 lot: 1.08097 - 1.08007 on the marked-up standard prices


async def test_points_swap_and_margin_repricing_use_the_cent_lot(env):  # noqa: F811
    cent = await env.account(AccountType.CENT, deposit="200")
    async with env.sm() as s:
        before = (await s.execute(select(Instrument.swap_mode, Instrument.swap_long)
                                  .where(Instrument.symbol == "EURUSD"))).one()
    async with env.sm() as s, s.begin():
        await s.execute(update(Instrument).where(Instrument.symbol == "EURUSD")
                        .values(swap_mode=SwapMode.POINTS, swap_long=D("-10")))
    try:
        r = await env.order(cent, BUY, "1")
        risk = RiskService(env.sm, env.engine)
        await risk.recalc_margins()
        assert (await env.get(Position, r.position_ticket)).margin == D("1080.01")
        day = date(2027, 3, 1)  # a Monday after the position opened
        async with env.sm() as s, s.begin():
            await s.execute(update(Position).where(Position.ticket == r.position_ticket)
                            .values(opened_at=datetime.now(UTC) - timedelta(days=1)))
        await risk.rollover(day)
        async with env.sm() as s:
            charge = await s.get(SwapCharge, (r.position_ticket, day))
        assert charge.amount == D("-10.00")  # -10 points * 0.00001 * 1,000 = -0.10 USD = -10 USC
    finally:
        async with env.sm() as s, s.begin():
            await s.execute(update(Instrument).where(Instrument.symbol == "EURUSD")
                            .values(swap_mode=before[0], swap_long=before[1]))
        await _close_all(env, cent)


async def _client_net_std_lots(e, instrument_id: int) -> Decimal:
    async with e.sm() as s:
        return D(await s.scalar(text(
            "SELECT COALESCE(SUM((CASE WHEN p.side = 'BUY' THEN p.volume ELSE -p.volume END) * g.lot_multiplier), 0) "
            "FROM positions p JOIN trading_accounts a ON a.login = p.account_login "
            "JOIN account_groups g ON g.id = a.group_id WHERE p.instrument_id = :i AND p.status = 'OPEN'"
        ).bindparams(i=instrument_id)))


async def test_house_net_limit_counts_standard_lots_across_account_types(env):  # noqa: F811
    cent = await env.account(AccountType.CENT, deposit="5000")
    std = await env.account()
    async with env.sm() as s:
        iid = await s.scalar(select(Instrument.id).where(Instrument.symbol == "EURUSD"))
    net = await _client_net_std_lots(env, iid)
    if net < 0:  # leftovers from other tests: make room on the buy side
        pytest.skip("database holds net short positions from another run")
    async with env.sm() as s, s.begin():
        s.add(ExposureLimit(group_id=None, instrument_id=iid, max_house_net_lots=net + D("0.5"), is_active=True))
    try:
        await env.order(cent, BUY, "40")  # 0.4 standard lots: within the limit
        with pytest.raises(ApiError) as over:
            await env.order(cent, BUY, "20")  # +0.2 would make 0.6
        assert over.value.code == "EXPOSURE_LIMIT"
        with pytest.raises(ApiError):
            await env.order(std, BUY, "0.2")  # the cent position counts against standard clients too
        await env.order(std, BUY, "0.1")
    finally:
        async with env.sm() as s, s.begin():
            await s.execute(delete(ExposureLimit).where(ExposureLimit.instrument_id == iid))
        await _close_all(env, cent)
        await _close_all(env, std)


async def test_per_account_limits_stay_in_the_accounts_own_lots(env):  # noqa: F811
    cent = await env.account(AccountType.CENT, deposit="5000")
    async with env.sm() as s, s.begin():
        iid = await s.scalar(select(Instrument.id).where(Instrument.symbol == "EURUSD"))
        s.add(ExposureLimit(group_id=env.gids["CENT-USC"], instrument_id=iid, max_position_lots=D("2"),
                            is_active=True))
    try:
        with pytest.raises(ApiError):
            await env.order(cent, BUY, "3")
        await env.order(cent, BUY, "2")
    finally:
        async with env.sm() as s, s.begin():
            await s.execute(delete(ExposureLimit).where(ExposureLimit.instrument_id == iid))
        await _close_all(env, cent)


async def test_back_office_exposure_is_in_standard_lots_and_shows_the_lot_size(ctx):  # noqa: F811
    e = ctx.env
    _, h = await ctx.staff()
    cent = await e.account(AccountType.CENT, deposit="5000")

    async def buy_lots() -> Decimal:
        rows = (await ctx.c.get(f"{A}/risk/exposure", headers=h)).json()
        return next((D(r["client_buy_lots"]) for r in rows if r["symbol"] == "EURUSD"), D(0))

    before = await buy_lots()
    await e.order(cent, BUY, "5")
    try:
        assert await buy_lots() - before == D("0.05")
        groups = {g["name"]: g for g in (await ctx.c.get(f"{A}/groups", headers=h)).json()}
        assert D(groups["CENT-USC"]["lot_multiplier"]) == D("0.01")
        gid = groups["CENT-USC"]["id"]  # booked positions depend on it: not editable
        r = await ctx.c.patch(f"{A}/groups/{gid}", headers=h, json={"lot_multiplier": "1"})
        assert r.status_code == 422
    finally:
        await _close_all(e, cent)


async def test_migration_refuses_while_cent_accounts_hold_trades(env):  # noqa: F811
    """Open positions were sized and margined in the old lot: changing it under them changes their value 100x."""
    spec = importlib.util.spec_from_file_location("m0005", MIGRATION)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)

    async def guard() -> None:
        async with env.sm() as s:
            await s.execute(text(migration.GUARD_SQL))
            await s.rollback()

    async with env.sm() as s:
        held = await s.scalar(text(
            "SELECT (SELECT count(*) FROM positions p JOIN trading_accounts a ON a.login = p.account_login "
            " WHERE p.status = 'OPEN' AND a.currency = 'USC') + (SELECT count(*) FROM orders o JOIN trading_accounts a "
            " ON a.login = o.account_login WHERE o.state = 'PLACED' AND a.currency = 'USC')"))
    if held == 0:
        await guard()
    cent = await env.account(AccountType.CENT, deposit="500")
    pending = await env.order(cent, OrderType.BUY_LIMIT, "1", price=D("1.07000"))
    with pytest.raises(DBAPIError, match="cent accounts"):
        await guard()
    await env.tx(env.engine.cancel_order, login=cent, ticket=pending.order_ticket)
    r = await env.order(cent, BUY, "1")
    with pytest.raises(DBAPIError, match="cent accounts"):
        await guard()
    await env.tx(env.engine.close, login=cent, ticket=r.position_ticket)
