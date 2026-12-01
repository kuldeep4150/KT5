"""Ledger service against a real PostgreSQL (the DB triggers enforce the invariants too).

    KT5_TEST_DATABASE_URL=postgresql://kt5:kt5@localhost:5432/kt5 pytest -m db
"""

from __future__ import annotations

import asyncio
import os
import uuid
from datetime import UTC, datetime
from decimal import Decimal

import fakeredis
import httpx
import pytest
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.api.market import MarketServices
from app.core.errors import ApiError
from app.finance.fx import StaticRates
from app.main import create_app
from app.market.cache import QuoteCache
from app.market.hub import MarketDataHub
from app.market.prices import PriceService
from app.market.pricing import PricingTable, SymbolPricing
from app.models import Instrument, JournalLine, Order, Position, TradingAccount, User
from app.models.enums import (
    AccountType,
    KycStatus,
    OrderAction,
    OrderState,
    OrderType,
    PositionStatus,
    Side,
    TradeReason,
    UserRole,
    UserStatus,
)
from app.services import ledger
from app.services.account_state import compute
from app.services.accounts import open_account
from tests.market_fakes import tick_msg

DSN = os.environ.get("KT5_TEST_DATABASE_URL")
pytestmark = [pytest.mark.db, pytest.mark.skipif(not DSN, reason="KT5_TEST_DATABASE_URL not set")]
D = Decimal
RATES = StaticRates({("EUR", "USD"): D("1.08")})


@pytest.fixture
async def sm():
    engine = create_async_engine((DSN or "").replace("postgresql://", "postgresql+asyncpg://", 1), pool_size=15)
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


async def _account(sm, kind: AccountType = AccountType.STANDARD) -> int:
    async with sm() as s, s.begin():
        u = User(email=f"l-{uuid.uuid4().hex[:10]}@example.com", password_hash="x", full_name="Ledger Test",
                 role=UserRole.CLIENT, status=UserStatus.ACTIVE, kyc_status=KycStatus.NONE)
        s.add(u)
        await s.flush()
        return (await open_account(s, user=u, account_type=kind, leverage=100)).login


def _key() -> str:
    return f"test:{uuid.uuid4().hex}"


async def _run(sm, fn, **kw):
    async with sm() as s, s.begin():
        return await fn(s, **kw)


async def _balances(sm, login: int) -> tuple[Decimal, Decimal]:
    async with sm() as s:
        a = await s.get(TradingAccount, login)
        return a.balance, a.credit


async def _no_drift(sm, login: int) -> bool:
    async with sm() as s:
        return (await s.execute(text("SELECT count(*) FROM v_account_balance_drift WHERE login = :l"),
                                {"l": login})).scalar() == 0


# ------------------------------------------------------------------ deposits
async def test_deposit_standard(sm):
    login = await _account(sm)
    r = await _run(sm, ledger.deposit, login=login, amount_usd="100.00", idempotency_key=_key())
    assert r.created and r.balance == D("100.00")
    async with sm() as s:
        lines = (await s.scalars(select(JournalLine).where(JournalLine.entry_id == r.entry_id))).all()
    assert len(lines) == 2 and await _no_drift(sm, login)


async def test_deposit_to_cent_account_converts_through_fx_pair(sm):
    login = await _account(sm, AccountType.CENT)
    r = await _run(sm, ledger.deposit, login=login, amount_usd="10.00", idempotency_key=_key())
    assert r.balance == D("1000.00")  # 10 USD = 1000 USC
    async with sm() as s:
        lines = (await s.scalars(select(JournalLine).where(JournalLine.entry_id == r.entry_id))).all()
    by_ccy: dict[str, list[Decimal]] = {}
    for ln in lines:
        by_ccy.setdefault(ln.currency.value, [D(0), D(0)])
        by_ccy[ln.currency.value][0] += ln.debit
        by_ccy[ln.currency.value][1] += ln.credit
    assert by_ccy == {"USD": [D("10.00"), D("10.00")], "USC": [D("1000.00"), D("1000.00")]}


async def test_deposit_rejects_sub_cent_amounts(sm):
    login = await _account(sm)
    with pytest.raises(ApiError) as e:
        await _run(sm, ledger.deposit, login=login, amount_usd="10.005", idempotency_key=_key())
    assert e.value.code == "INVALID_AMOUNT"


async def test_replayed_key_posts_once(sm):
    login = await _account(sm)
    key = _key()
    first = await _run(sm, ledger.deposit, login=login, amount_usd="50", idempotency_key=key)
    again = await _run(sm, ledger.deposit, login=login, amount_usd="50", idempotency_key=key)
    assert first.created and not again.created and again.entry_id == first.entry_id
    assert (await _balances(sm, login))[0] == D("50.00")


async def test_concurrent_retries_of_one_deposit_post_once(sm):
    login = await _account(sm)
    key = _key()
    results = await asyncio.gather(*[_run(sm, ledger.deposit, login=login, amount_usd="25", idempotency_key=key)
                                     for _ in range(10)])
    assert sum(r.created for r in results) == 1 and len({r.entry_id for r in results}) == 1
    assert (await _balances(sm, login))[0] == D("25.00")


async def test_reused_key_for_a_different_operation_is_a_conflict_not_a_fake_success(sm):
    """Before the fix: a withdrawal from B reusing A's deposit key returned created=False
    and B's untouched balance, so the caller believed $300 left B."""
    a, b = await _account(sm), await _account(sm)
    await _run(sm, ledger.deposit, login=b, amount_usd="500", idempotency_key=_key())
    key = _key()
    await _run(sm, ledger.deposit, login=a, amount_usd="100", idempotency_key=key)
    for fn, kw in ((ledger.withdraw, dict(login=b, amount_usd="300", state=_no_state)),  # other account + op
                   (ledger.deposit, dict(login=b, amount_usd="100")),  # same op, other account
                   (ledger.deposit, dict(login=a, amount_usd="101")),  # same account, other amount
                   (ledger.credit_in, dict(login=a, amount="100"))):  # same account, other op
        with pytest.raises(ApiError) as e:
            await _run(sm, fn, idempotency_key=key, **kw)
        assert e.value.code == "IDEMPOTENCY_CONFLICT"
    assert await _balances(sm, a) == (D("100.00"), D("0.00")) and (await _balances(sm, b))[0] == D("500.00")


async def test_true_withdrawal_replay_still_succeeds_after_funds_are_gone(sm):
    login = await _account(sm)
    await _run(sm, ledger.deposit, login=login, amount_usd="40", idempotency_key=_key())
    key = _key()
    first = await _run(sm, ledger.withdraw, login=login, amount_usd="40", idempotency_key=key, state=_no_state)
    again = await _run(sm, ledger.withdraw, login=login, amount_usd="40", idempotency_key=key, state=_no_state)
    assert first.created and not again.created and again.balance == D("0.00")  # not INSUFFICIENT_FUNDS


async def test_max_amount_deposit_into_cent_account_fits(sm):
    login = await _account(sm, AccountType.CENT)
    r = await _run(sm, ledger.deposit, login=login, amount_usd="1000000000000.00", idempotency_key=_key())
    assert r.balance == D("100000000000000.00")
    with pytest.raises(ApiError) as e:
        await _run(sm, ledger.deposit, login=login, amount_usd="999999999999999.99", idempotency_key=_key())
    assert e.value.code == "INVALID_AMOUNT"  # clean 422, not a DB overflow


# ------------------------------------------------------------------ withdrawals
async def _no_state(acct):  # accounts without positions never call it
    raise AssertionError("state should not be needed")


async def test_withdraw_limits_and_credit_is_not_withdrawable(sm):
    login = await _account(sm)
    await _run(sm, ledger.deposit, login=login, amount_usd="100", idempotency_key=_key())
    await _run(sm, ledger.credit_in, login=login, amount="50", idempotency_key=_key())
    with pytest.raises(ApiError) as e:
        await _run(sm, ledger.withdraw, login=login, amount_usd="120", idempotency_key=_key(), state=_no_state)
    assert e.value.code == "INSUFFICIENT_FUNDS"
    r = await _run(sm, ledger.withdraw, login=login, amount_usd="100", idempotency_key=_key(), state=_no_state)
    assert (r.balance, r.credit) == (D("0.00"), D("50.00"))


async def test_cent_withdrawal(sm):
    login = await _account(sm, AccountType.CENT)
    await _run(sm, ledger.deposit, login=login, amount_usd="10", idempotency_key=_key())
    r = await _run(sm, ledger.withdraw, login=login, amount_usd="5", idempotency_key=_key(), state=_no_state)
    assert r.balance == D("500.00") and await _no_drift(sm, login)


async def test_parallel_withdrawals_cannot_overdraw(sm):
    login = await _account(sm)
    await _run(sm, ledger.deposit, login=login, amount_usd="100", idempotency_key=_key())

    async def attempt():
        try:
            await _run(sm, ledger.withdraw, login=login, amount_usd="30", idempotency_key=_key(), state=_no_state)
            return True
        except ApiError as exc:
            assert exc.code == "INSUFFICIENT_FUNDS"
            return False

    ok = await asyncio.gather(*[attempt() for _ in range(10)])
    assert sum(ok) == 3 and (await _balances(sm, login))[0] == D("10.00")  # row lock serializes the checks


async def _open_eurusd_position(sm, login: int, side: Side = Side.BUY, price: str = "1.08000",
                                margin: str = "1080.00") -> int:
    async with sm() as s, s.begin():
        inst = await s.scalar(select(Instrument).where(Instrument.symbol == "EURUSD"))
        o = Order(account_login=login, instrument_id=inst.id, order_type=OrderType(side.value),
                  action=OrderAction.OPEN, state=OrderState.FILLED, reason=TradeReason.CLIENT,
                  volume_initial=D("1"), volume_current=D("0"))
        s.add(o)
        await s.flush()
        p = Position(account_login=login, instrument_id=inst.id, side=side, status=PositionStatus.OPEN,
                     volume_initial=D("1"), volume=D("1"), price_open=D(price), margin=D(margin),
                     opening_order_ticket=o.ticket, opened_at=datetime.now(UTC))
        s.add(p)
        await s.flush()
        return p.ticket


def _state_at(bid: str | None, ask: str | None = None):
    async def fn(acct):
        async with fn.sm() as s:  # type: ignore[attr-defined]
            return await compute(s, acct, lambda sym: None if bid is None else (D(bid), D(ask or bid)), RATES)
    return fn


async def test_withdrawal_with_open_positions_respects_free_margin_and_margin_call(sm):
    login = await _account(sm)
    await _run(sm, ledger.deposit, login=login, amount_usd="2000", idempotency_key=_key())
    await _open_eurusd_position(sm, login)  # margin 1080
    st = _state_at("1.07900")  # floating -100 -> equity 1900, free margin 820
    st.sm = sm  # type: ignore[attr-defined]
    with pytest.raises(ApiError) as e:
        await _run(sm, ledger.withdraw, login=login, amount_usd="821", idempotency_key=_key(), state=st)
    assert e.value.code == "INSUFFICIENT_FREE_MARGIN"
    # 820 is within free margin but would leave equity 1080 = margin level 100%; 1 more cent breaches it
    with pytest.raises(ApiError) as e:
        await _run(sm, ledger.withdraw, login=login, amount_usd="820.01", idempotency_key=_key(), state=st)
    assert e.value.code in ("INSUFFICIENT_FREE_MARGIN", "MARGIN_CALL_RISK")
    r = await _run(sm, ledger.withdraw, login=login, amount_usd="800", idempotency_key=_key(), state=st)
    assert r.balance == D("1200.00")
    unpriced = _state_at(None)
    unpriced.sm = sm  # type: ignore[attr-defined]
    with pytest.raises(ApiError) as e:
        await _run(sm, ledger.withdraw, login=login, amount_usd="1", idempotency_key=_key(), state=unpriced)
    assert e.value.code == "PRICE_UNAVAILABLE"  # never withdraw against an equity we can't compute


# ------------------------------------------------------------------ credit
async def test_credit_in_and_out(sm):
    login = await _account(sm)
    await _run(sm, ledger.credit_in, login=login, amount="30", idempotency_key=_key())
    with pytest.raises(ApiError) as e:
        await _run(sm, ledger.credit_out, login=login, amount="31", idempotency_key=_key())
    assert e.value.code == "INSUFFICIENT_CREDIT"
    r = await _run(sm, ledger.credit_out, login=login, amount="30", idempotency_key=_key())
    assert (r.balance, r.credit) == (D("0.00"), D("0.00")) and await _no_drift(sm, login)


# ------------------------------------------------------------------ trade results / NBP
async def test_trade_result_books_profit_commission_and_swap_once(sm):
    login = await _account(sm)
    await _run(sm, ledger.deposit, login=login, amount_usd="1000", idempotency_key=_key())
    deal = int(uuid.uuid4().int % 10**9) + 900_000_000
    r = await _run(sm, ledger.post_trade_result, login=login, deal_ticket=deal, profit=D("100.00"),
                   commission=D("7.00"), swap=D("-2.00"))
    assert r.balance == D("1091.00")
    again = await _run(sm, ledger.post_trade_result, login=login, deal_ticket=deal, profit=D("100.00"),
                       commission=D("7.00"), swap=D("-2.00"))
    assert not again.created and again.balance == D("1091.00")
    assert await _run(sm, ledger.post_trade_result, login=login, deal_ticket=deal + 1, profit=D("0")) is None
    with pytest.raises(ValueError):
        await _run(sm, ledger.post_trade_result, login=login, deal_ticket=deal + 2, profit=D("1.005"))


async def test_negative_balance_protection(sm):
    login = await _account(sm)
    await _run(sm, ledger.deposit, login=login, amount_usd="100", idempotency_key=_key())
    await _run(sm, ledger.post_trade_result, login=login, deal_ticket=int(uuid.uuid4().int % 10**9),
               profit=D("-140.00"))
    assert (await _balances(sm, login))[0] == D("-40.00")
    r = await _run(sm, ledger.reset_negative_balance, login=login)
    assert r.balance == D("0.00")
    assert await _run(sm, ledger.reset_negative_balance, login=login) is None  # nothing left to reset
    assert await _no_drift(sm, login)


async def test_negative_balance_not_reset_while_positions_are_open(sm):
    login = await _account(sm)
    await _run(sm, ledger.post_trade_result, login=login, deal_ticket=int(uuid.uuid4().int % 10**9),
               profit=D("-5.00"))
    await _open_eurusd_position(sm, login)
    assert await _run(sm, ledger.reset_negative_balance, login=login) is None


# ------------------------------------------------------------------ reversals
async def _admin_id(sm) -> uuid.UUID:
    async with sm() as s, s.begin():
        u = User(email=f"a-{uuid.uuid4().hex[:10]}@example.com", password_hash="x", full_name="Admin",
                 role=UserRole.ADMIN, status=UserStatus.ACTIVE, kyc_status=KycStatus.NONE)
        s.add(u)
        await s.flush()
        return u.id


async def test_reversal_once_and_rules(sm):
    login = await _account(sm)
    admin = await _admin_id(sm)
    dep = await _run(sm, ledger.deposit, login=login, amount_usd="60", idempotency_key=_key())
    rev = await _run(sm, ledger.reverse, entry_id=dep.entry_id, created_by=admin, reason="test")
    assert rev.created and rev.balance == D("0.00")
    again = await _run(sm, ledger.reverse, entry_id=dep.entry_id, created_by=admin, reason="test")
    assert not again.created and again.entry_id == rev.entry_id
    with pytest.raises(ApiError) as e:
        await _run(sm, ledger.reverse, entry_id=rev.entry_id, created_by=admin, reason="undo the undo")
    assert e.value.code == "NOT_REVERSIBLE"
    # can't reverse a deposit whose money has already left
    dep2 = await _run(sm, ledger.deposit, login=login, amount_usd="20", idempotency_key=_key())
    await _run(sm, ledger.withdraw, login=login, amount_usd="20", idempotency_key=_key(), state=_no_state)
    with pytest.raises(ApiError) as e:
        await _run(sm, ledger.reverse, entry_id=dep2.entry_id, created_by=admin, reason="late")
    assert e.value.code == "INSUFFICIENT_FUNDS"


async def test_reversing_spent_credit_is_a_clean_rejection(sm):
    login = await _account(sm)
    admin = await _admin_id(sm)
    cin = await _run(sm, ledger.credit_in, login=login, amount="10", idempotency_key=_key())
    await _run(sm, ledger.credit_out, login=login, amount="10", idempotency_key=_key())
    with pytest.raises(ApiError) as e:
        await _run(sm, ledger.reverse, entry_id=cin.entry_id, created_by=admin, reason="x")
    assert e.value.code == "INSUFFICIENT_CREDIT"


async def test_whole_ledger_balances_per_currency(sm):
    async with sm() as s:
        rows = (await s.execute(text("SELECT currency, sum(debit), sum(credit) FROM journal_lines GROUP BY currency"))).all()
    assert rows and all(d == c for _, d, c in rows)


# ------------------------------------------------------------------ API: state + history
@pytest.fixture
async def api(sm):
    async with sm() as s:
        gid = (await s.execute(text("SELECT id FROM account_groups WHERE name = 'STANDARD-USD'"))).scalar()
    table = PricingTable({gid: {"EURUSD": SymbolPricing(1, "EURUSD", "EURUSD", 5, 0, 0, 3000)}},
                         {"STANDARD-USD": gid})
    cache = QuoteCache()
    cache.connected = True
    market = MarketServices(cache=cache, pricing=lambda: table, prices=PriceService(cache, lambda: table),
                            hub=MarketDataHub(cache, lambda: table), default_group="STANDARD-USD", rates=RATES)
    app = create_app(market, sessionmaker=sm, redis=fakeredis.FakeAsyncRedis())
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        yield c, cache


async def test_state_and_history_endpoints(sm, api):
    c, cache = api
    email = f"s-{uuid.uuid4().hex[:10]}@example.com"
    await c.post("/api/v1/auth/register", json={"email": email, "password": "state-test-password", "phone": "+919800000000", "full_name": "S"})
    tok = (await c.post("/api/v1/auth/login", json={"email": email, "password": "state-test-password"})).json()
    h = {"Authorization": f"Bearer {tok['access_token']}"}
    login = (await c.post("/api/v1/accounts", json={"account_type": "STANDARD"}, headers=h)).json()["login"]
    await _run(sm, ledger.deposit, login=login, amount_usd="2000", idempotency_key=_key())
    await _run(sm, ledger.credit_in, login=login, amount="100", idempotency_key=_key())
    await _open_eurusd_position(sm, login)
    cache.apply_tick(tick_msg("EURUSD", "1.07900", "1.07902"))

    st = (await c.get(f"/api/v1/accounts/{login}/state", headers=h)).json()
    assert (st["balance"], st["credit"], st["floating"], st["equity"]) == ("2000.00", "100.00", "-100.00", "2000.00")
    assert (st["margin"], st["free_margin"], st["margin_level"], st["complete"]) == ("1080.00", "920.00", "185.19", True)

    hist = (await c.get(f"/api/v1/accounts/{login}/ledger", headers=h)).json()
    assert [(x["entry_type"], x["ledger"], x["amount"], x["balance_after"]) for x in hist] == [
        ("CREDIT_IN", "CREDIT", "100.00", "100.00"), ("DEPOSIT", "BALANCE", "2000.00", "2000.00")]
    other = (await c.get("/api/v1/accounts/1/ledger", headers=h))
    assert other.status_code == 404
