"""Trading engine against a real PostgreSQL.

    KT5_TEST_DATABASE_URL=postgresql://kt5:kt5@localhost:5432/kt5 pytest -m db

Prices: raw EURUSD 1.08000/1.08002; STANDARD-USD marks up 10 points
(-> 1.07995/1.08007), CENT-USC trades raw. Quotes never go stale on their own:
the cache uses a fixed clock.
"""

from __future__ import annotations

import asyncio
import os
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import fakeredis
import httpx
import pytest
from sqlalchemy import delete, select, text, update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.api.market import MarketServices
from app.core.errors import ApiError
from app.engine.service import OrderRequest, TradingEngine
from app.engine.worker import TriggerWorker
from app.finance.fx import LiveRates
from app.main import create_app
from app.market.cache import QuoteCache
from app.market.hub import MarketDataHub
from app.market.prices import PriceService
from app.market.pricing import PricingTable, SymbolPricing
from app.market.quote import QuoteStatus
from app.models import Deal, GroupSymbol, Instrument, Order, Position, TradingAccount, User
from app.models.enums import (
    AccountType,
    DealEntry,
    KycStatus,
    OrderState,
    OrderTimeInForce,
    OrderType,
    PositionStatus,
    SymbolTradeMode,
    TradeReason,
    UserRole,
    UserStatus,
)
from app.services import ledger
from app.services.account_state import load_fx_pairs
from app.services.accounts import open_account
from tests.market_fakes import tick_msg

DSN = os.environ.get("KT5_TEST_DATABASE_URL")
pytestmark = [pytest.mark.db, pytest.mark.skipif(not DSN, reason="KT5_TEST_DATABASE_URL not set")]
D = Decimal
BUY, SELL = OrderType.BUY, OrderType.SELL


class Env:
    def __init__(self, sm, cache, engine, worker, table, gids):
        self.sm, self.cache, self.engine, self.worker, self.table, self.gids = sm, cache, engine, worker, table, gids

    def tick(self, symbol: str, bid: str, ask: str, status: QuoteStatus | None = None) -> None:
        self.cache.apply_tick(tick_msg(symbol, bid, ask))
        if status is not None:
            self.cache.apply_status(symbol, status)

    async def tx(self, fn, **kw):
        """Like the API's transaction(): commit on success, and on ApiError(commit=True)."""
        async with self.sm() as s:
            try:
                r = await fn(s, **kw)
                await s.commit()
                return r
            except ApiError as exc:
                await (s.commit() if exc.commit else s.rollback())
                raise

    async def account(self, kind: AccountType = AccountType.STANDARD, deposit: str = "10000") -> int:
        async with self.sm() as s, s.begin():
            u = User(email=f"e-{uuid.uuid4().hex[:10]}@example.com", password_hash="x", full_name="Engine",
                     role=UserRole.CLIENT, status=UserStatus.ACTIVE, kyc_status=KycStatus.NONE)
            s.add(u)
            await s.flush()
            login = (await open_account(s, user=u, account_type=kind, leverage=100)).login
        if D(deposit) > 0:
            await self.tx(ledger.deposit, login=login, amount_usd=deposit, idempotency_key=uuid.uuid4().hex)
        return login

    async def order(self, login: int, otype: OrderType = BUY, volume: str = "1", **kw):
        return await self.tx(self.engine.submit, login=login,
                             req=OrderRequest(kw.pop("symbol", "EURUSD"), otype, D(volume), **kw))

    async def get(self, model, key):
        async with self.sm() as s:
            return await s.get(model, key)

    async def balance(self, login: int) -> Decimal:
        return (await self.get(TradingAccount, login)).balance


@pytest.fixture
async def env():
    engine_db = create_async_engine((DSN or "").replace("postgresql://", "postgresql+asyncpg://", 1), pool_size=15)
    sm = async_sessionmaker(engine_db, expire_on_commit=False)
    async with sm() as s:
        gids = dict((await s.execute(text("SELECT name, id FROM account_groups"))).all())
        iids = dict((await s.execute(text("SELECT symbol, id FROM instruments"))).all())
    pricing = {
        gids["STANDARD-USD"]: {"EURUSD": SymbolPricing(iids["EURUSD"], "EURUSD", "EURUSD", 5, 10, 0, 3000),
                               "USDJPY": SymbolPricing(iids["USDJPY"], "USDJPY", "USDJPY", 3, 0, 0, 3000)},
        gids["CENT-USC"]: {"EURUSD": SymbolPricing(iids["EURUSD"], "EURUSD", "EURUSD", 5, 0, 0, 3000)},
    }
    table = PricingTable(pricing, {"STANDARD-USD": gids["STANDARD-USD"], "CENT-USC": gids["CENT-USC"]})
    cache = QuoteCache(clock_ms=lambda: 0)  # fixed clock: quotes stay fresh unless a test marks them
    cache.connected = True
    pairs = await load_fx_pairs(sm)
    prices = PriceService(cache, lambda: table)
    eng = TradingEngine(prices, LiveRates(cache.get, pairs), LiveRates(cache.get, pairs, allow_stale=True))
    worker = TriggerWorker(sm, eng, cache, lambda: table)
    e = Env(sm, cache, eng, worker, table, gids)
    e.tick("EURUSD", "1.08000", "1.08002")
    e.tick("USDJPY", "150.000", "150.010")
    async with sm() as s, s.begin():  # STANDARD charges 3.50/lot/side on EURUSD
        await s.execute(delete(GroupSymbol).where(GroupSymbol.group_id == gids["STANDARD-USD"]))
        s.add(GroupSymbol(group_id=gids["STANDARD-USD"], instrument_id=iids["EURUSD"], enabled=True,
                          commission_per_lot=D("3.50")))
    yield e
    async with sm() as s, s.begin():
        await s.execute(delete(GroupSymbol).where(GroupSymbol.group_id == gids["STANDARD-USD"]))
    await engine_db.dispose()


async def _reject(coro) -> ApiError:
    with pytest.raises(ApiError) as e:
        await coro
    return e.value


# ------------------------------------------------------------------ market orders
async def test_buy_fills_at_group_ask_books_commission_and_margin(env):
    login = await env.account()
    r = await env.order(login, BUY, "1")
    assert r.state == OrderState.FILLED and r.price == D("1.08007")  # STANDARD ask, not raw
    pos = await env.get(Position, r.position_ticket)
    assert (pos.status, pos.volume, pos.price_open, pos.commission) == (PositionStatus.OPEN, 1, D("1.08007"), D("3.50"))
    assert pos.margin == D("1080.01")  # 1000 EUR at EURUSD mid 1.08001
    deal = await env.get(Deal, r.deal_ticket)
    assert (deal.entry, deal.price, deal.quote_bid, deal.quote_ask) == (DealEntry.IN, D("1.08007"), D("1.07995"),
                                                                       D("1.08007"))
    assert deal.journal_entry_id is not None and await env.balance(login) == D("9996.50")


async def test_sell_fills_at_bid_and_hedged_positions_coexist(env):
    login = await env.account()
    b = await env.order(login, BUY, "1")
    s_ = await env.order(login, SELL, "1")
    assert s_.price == D("1.07995") and s_.position_ticket != b.position_ticket
    async with env.sm() as s:
        n = len((await s.scalars(select(Position).where(Position.account_login == login,
                                                        Position.status == PositionStatus.OPEN))).all())
    assert n == 2  # never netted


async def test_close_books_profit_and_partial_close_keeps_the_rest(env):
    login = await env.account()
    r = await env.order(login, BUY, "1")
    env.tick("EURUSD", "1.08100", "1.08102")  # STANDARD bid 1.08095
    part = await env.tx(env.engine.close, login=login, ticket=r.position_ticket, volume=D("0.4"))
    assert part.profit == D("35.20")  # 0.00088 * 40,000
    pos = await env.get(Position, r.position_ticket)
    assert (pos.status, pos.volume, pos.margin) == (PositionStatus.OPEN, D("0.6"), D("648.01"))
    rest = await env.tx(env.engine.close, login=login, ticket=r.position_ticket)
    assert rest.profit == D("52.80")
    pos = await env.get(Position, r.position_ticket)
    assert (pos.status, pos.margin, pos.realized_profit, pos.price_close) == (PositionStatus.CLOSED, 0, D("88.00"),
                                                                              D("1.08095"))
    # 10000 - 3.50 open fee + 88 profit; closing costs nothing
    assert await env.balance(login) == D("10084.50")
    async with env.sm() as s:
        drift = (await s.execute(text("SELECT count(*) FROM v_account_balance_drift WHERE login=:l"),
                                 {"l": login})).scalar()
    assert drift == 0


async def test_cent_account_margin_and_profit_in_usc(env):
    login = await env.account(AccountType.CENT, deposit="200")  # 20,000 USC
    r = await env.order(login, BUY, "0.1")
    assert r.price == D("1.08002")  # CENT trades raw here
    assert (await env.get(Position, r.position_ticket)).margin == D("108.00")  # 1 EUR = 1.08001 USD
    env.tick("EURUSD", "1.08102", "1.08104")
    out = await env.tx(env.engine.close, login=login, ticket=r.position_ticket)
    assert out.profit == D("10.00")  # 0.001 * 100 EUR = 0.10 USD = 10 USC


async def test_jpy_profit_is_converted_to_usd(env):
    login = await env.account()
    r = await env.order(login, BUY, "1", symbol="USDJPY")
    assert r.price == D("150.010")
    env.tick("USDJPY", "150.510", "150.520")
    out = await env.tx(env.engine.close, login=login, ticket=r.position_ticket)
    assert out.profit == D("332.19")  # 0.5 * 100,000 = 50,000 JPY / mid 150.515 = 332.193...


# ------------------------------------------------------------------ rejections are recorded
async def test_not_enough_money_is_rejected_and_recorded(env):
    login = await env.account(deposit="100")
    err = await _reject(env.order(login, BUY, "1"))
    assert err.code == "NOT_ENOUGH_MONEY" and await env.balance(login) == D("100.00")
    async with env.sm() as s:
        o = await s.scalar(select(Order).where(Order.account_login == login))
    assert (o.state, o.reject_code) == (OrderState.REJECTED, "NOT_ENOUGH_MONEY")


@pytest.mark.parametrize("status,code", [(QuoteStatus.STALE, "PRICE_STALE"), (QuoteStatus.SUSPECT, "PRICE_SUSPECT")])
async def test_no_execution_on_stale_or_suspect_prices(env, status, code):
    login = await env.account()
    env.tick("EURUSD", "1.08000", "1.08002", status=status)
    assert (await _reject(env.order(login, BUY, "1"))).code == code


async def test_requote_and_recorded_slippage(env):
    login = await env.account()
    err = await _reject(env.order(login, BUY, "1", price=D("1.07900"), deviation_points=10))
    assert err.code == "REQUOTE"  # fill would be 1.08007: 107 points worse than seen
    ok = await env.order(login, BUY, "1", price=D("1.07900"), deviation_points=200)
    assert ok.state == OrderState.FILLED and ok.slippage_points == D("107")


async def test_stops_and_volume_validation(env):
    login = await env.account()
    assert (await _reject(env.order(login, BUY, "1", sl=D("1.08100")))).code == "INVALID_SL"
    assert (await _reject(env.order(login, BUY, "1", tp=D("1.07900")))).code == "INVALID_TP"
    assert (await _reject(env.order(login, BUY, "0.015"))).code == "VOLUME_STEP"
    assert (await _reject(env.order(login, BUY, "1", sl=D("1.079001")))).code == "INVALID_SL"  # off grid
    r = await env.order(login, BUY, "1", sl=D("1.07500"), tp=D("1.09000"))
    pos = await env.get(Position, r.position_ticket)
    assert (pos.sl, pos.tp) == (D("1.07500"), D("1.09000"))


async def test_client_request_id_makes_retries_safe(env):
    login = await env.account()
    a = await env.order(login, BUY, "1", client_request_id="click-1")
    b = await env.order(login, BUY, "1", client_request_id="click-1")
    assert b.replay and (b.order_ticket, b.position_ticket) == (a.order_ticket, a.position_ticket)
    assert (await _reject(env.order(login, BUY, "2", client_request_id="click-1"))).code == "IDEMPOTENCY_CONFLICT"
    poor = await env.account(deposit="10")
    assert (await _reject(env.order(poor, BUY, "1", client_request_id="c"))).code == "NOT_ENOUGH_MONEY"
    assert (await _reject(env.order(poor, BUY, "1", client_request_id="c"))).code == "NOT_ENOUGH_MONEY"  # replayed


async def test_account_and_symbol_permissions(env):
    login = await env.account()
    r = await env.order(login, BUY, "1")
    async with env.sm() as s, s.begin():
        await s.execute(update(TradingAccount).where(TradingAccount.login == login).values(trade_allowed=False))
    assert (await _reject(env.order(login, BUY, "1"))).code == "TRADE_DISABLED"
    assert (await _reject(env.tx(env.engine.close, login=login, ticket=r.position_ticket))).code == "TRADE_DISABLED"
    async with env.sm() as s, s.begin():
        await s.execute(update(TradingAccount).where(TradingAccount.login == login).values(trade_allowed=True))
        await s.execute(update(Instrument).where(Instrument.symbol == "EURUSD")
                        .values(trade_mode=SymbolTradeMode.CLOSE_ONLY))
    try:
        assert (await _reject(env.order(login, BUY, "1"))).code == "TRADE_MODE"
        assert (await env.tx(env.engine.close, login=login, ticket=r.position_ticket)).state == OrderState.FILLED
    finally:
        async with env.sm() as s, s.begin():
            await s.execute(update(Instrument).where(Instrument.symbol == "EURUSD")
                            .values(trade_mode=SymbolTradeMode.FULL))


async def test_cannot_touch_another_accounts_position(env):
    a, b = await env.account(), await env.account()
    r = await env.order(a, BUY, "1")
    assert (await _reject(env.tx(env.engine.close, login=b, ticket=r.position_ticket))).code == "POSITION_NOT_FOUND"


async def test_modify_position_stops(env):
    login = await env.account()
    r = await env.order(login, BUY, "1")
    pos = await env.tx(env.engine.modify_position, login=login, ticket=r.position_ticket, sl=D("1.07000"), tp=None)
    assert (pos.sl, pos.tp) == (D("1.07000"), None)
    err = await _reject(env.tx(env.engine.modify_position, login=login, ticket=r.position_ticket, sl=D("1.08000"),
                               tp=None))
    assert err.code == "INVALID_SL"  # above STANDARD bid 1.07995


# ------------------------------------------------------------------ pending orders + worker
async def test_buy_limit_waits_then_fills_at_its_set_price_via_worker(env):
    login = await env.account()
    err = await _reject(env.order(login, OrderType.BUY_LIMIT, "1", price=D("1.08100")))
    assert err.code == "INVALID_PRICE"  # a buy limit must be below the ask
    r = await env.order(login, OrderType.BUY_LIMIT, "1", price=D("1.07900"))
    assert r.state == OrderState.PLACED and r.position_ticket is None
    await env.worker.process_symbol("EURUSD")
    assert (await env.get(Order, r.order_ticket)).state == OrderState.PLACED  # not reached yet
    env.tick("EURUSD", "1.07890", "1.07892")  # STANDARD ask 1.07897 <= 1.07900
    assert await env.worker.process_symbol("EURUSD") >= 1
    o = await env.get(Order, r.order_ticket)
    assert o.state == OrderState.FILLED and o.triggered_at is not None
    async with env.sm() as s:
        pos = await s.scalar(select(Position).where(Position.opening_order_ticket == r.order_ticket))
        deal = await s.scalar(select(Deal).where(Deal.order_ticket == r.order_ticket))
    assert pos.price_open == D("1.07900") and deal.slippage_points == D("0")  # not the better market price
    assert deal.quote_ask == D("1.07897")


async def test_triggered_pending_without_margin_is_rejected_not_filled(env):
    login = await env.account(deposit="2000")
    await env.order(login, OrderType.BUY_LIMIT, "1", price=D("1.07900"))
    await env.order(login, OrderType.BUY_LIMIT, "1", price=D("1.07900"))  # each needs ~1080 margin
    env.tick("EURUSD", "1.07890", "1.07892")
    await env.worker.process_symbol("EURUSD")
    async with env.sm() as s:
        states = sorted(o.state.value + ":" + (o.reject_code or "") for o in (await s.scalars(
            select(Order).where(Order.account_login == login))).all())
    assert states == ["FILLED:", "REJECTED:NOT_ENOUGH_MONEY"]


async def test_cancel_and_expire_pending(env):
    login = await env.account()
    a = await env.order(login, OrderType.SELL_LIMIT, "1", price=D("1.09000"))
    assert (await env.tx(env.engine.cancel_order, login=login, ticket=a.order_ticket)).state == OrderState.CANCELED
    b = await env.order(login, OrderType.SELL_STOP, "1", price=D("1.07000"), time_in_force=OrderTimeInForce.SPECIFIED,
                        expiration_at=datetime.now(UTC) + timedelta(minutes=5))
    env.engine.clock = lambda: datetime.now(UTC) + timedelta(minutes=6)
    try:
        assert await env.worker.expire() >= 1
    finally:
        env.engine.clock = lambda: datetime.now(UTC)
    assert (await env.get(Order, b.order_ticket)).state == OrderState.EXPIRED


async def test_stop_loss_closes_at_its_set_price_even_after_a_gap(env):
    login = await env.account()
    r = await env.order(login, BUY, "1", sl=D("1.07500"))
    env.tick("EURUSD", "1.07400", "1.07402")  # gapped through: STANDARD bid 1.07395
    assert await env.worker.process_symbol("EURUSD") >= 1
    pos = await env.get(Position, r.position_ticket)
    assert (pos.status, pos.close_reason, pos.price_close) == (PositionStatus.CLOSED, TradeReason.SL, D("1.07500"))
    async with env.sm() as s:
        out = await s.scalar(select(Deal).where(Deal.position_ticket == r.position_ticket,
                                                Deal.entry == DealEntry.OUT))
    assert (out.reason, out.price_requested, out.slippage_points) == (TradeReason.SL, D("1.07500"), D("0"))
    assert (out.price, out.quote_bid, out.profit) == (D("1.07500"), D("1.07395"), D("-507.00"))


async def test_take_profit(env):
    login = await env.account()
    r = await env.order(login, SELL, "1", tp=D("1.07000"))
    env.tick("EURUSD", "1.06990", "1.06992")  # STANDARD ask 1.06997 <= TP
    assert await env.worker.process_symbol("EURUSD") >= 1
    pos = await env.get(Position, r.position_ticket)
    assert (pos.close_reason, pos.price_close) == (TradeReason.TP, D("1.07000"))  # not the better market price


async def test_a_batch_runs_stops_and_pendings_but_only_for_watched_symbols(env, monkeypatch):
    login = await env.account()
    stopped = await env.order(login, BUY, "1", sl=D("1.07500"))
    waiting = await env.order(login, OrderType.BUY_LIMIT, "0.1", price=D("1.07000"))
    seen: list[str] = []
    real = env.worker.process_symbol

    async def spy(symbol):
        seen.append(symbol)
        return await real(symbol)

    monkeypatch.setattr(env.worker, "process_symbol", spy)
    watched = await env.worker.watched()
    assert (await env.get(Position, stopped.position_ticket)).instrument_id in watched
    assert (await env.get(Order, waiting.order_ticket)).instrument_id in watched
    env.tick("EURUSD", "1.06900", "1.06902")  # through the stop and the limit
    await env.worker.process_batch({"EURUSD", "NOT_A_SYMBOL"})
    assert seen == ["EURUSD"]
    assert (await env.get(Position, stopped.position_ticket)).close_reason == TradeReason.SL
    assert (await env.get(Order, waiting.order_ticket)).state == OrderState.FILLED


@pytest.mark.parametrize(("sl", "tp", "spike", "why"), [
    ("1.07500", None, ("1.07400", "1.07402"), TradeReason.SL),
    (None, "1.08500", ("1.08600", "1.08602"), TradeReason.TP),
])
async def test_a_level_reached_for_a_moment_still_closes_at_that_level(env, sl, tp, spike, why):
    worker = TriggerWorker(env.sm, env.engine, env.cache, lambda: env.table, touch=True)
    login = await env.account()
    r = await env.order(login, BUY, "1", sl=sl and D(sl), tp=tp and D(tp))
    await asyncio.sleep(1.2)  # past the clock margin
    env.tick("EURUSD", *spike)
    env.tick("EURUSD", "1.08000", "1.08002")  # back before the worker looks
    await worker.process_batch({"EURUSD"})
    pos = await env.get(Position, r.position_ticket)
    assert (pos.status, pos.close_reason, pos.price_close) == (PositionStatus.CLOSED, why, D(sl or tp))
    async with env.sm() as s:
        deal = await s.scalar(select(Deal).where(Deal.position_ticket == r.position_ticket,
                                                 Deal.entry == DealEntry.OUT))
    assert deal.quote_bid == D(spike[0]) - D("0.00005")  # the quote that reached it
    assert not worker._seen


@pytest.mark.parametrize(("otype", "price", "spike"), [
    (OrderType.BUY_LIMIT, "1.07500", ("1.07400", "1.07402")),
    (OrderType.SELL_LIMIT, "1.08500", ("1.08600", "1.08602")),
    (OrderType.BUY_STOP, "1.08500", ("1.08600", "1.08602")),
    (OrderType.SELL_STOP, "1.07500", ("1.07400", "1.07402")),
])
async def test_a_pending_price_reached_for_a_moment_fills_at_that_price(env, otype, price, spike):
    worker = TriggerWorker(env.sm, env.engine, env.cache, lambda: env.table, touch=True)
    login = await env.account()
    r = await env.order(login, otype, "0.1", price=D(price))
    await asyncio.sleep(1.2)  # past the clock margin
    env.tick("EURUSD", *spike)
    env.tick("EURUSD", "1.08000", "1.08002")  # back before the worker looks
    await worker.process_batch({"EURUSD"})
    order = await env.get(Order, r.order_ticket)
    assert (order.state, order.price_fill) == (OrderState.FILLED, D(price))


async def test_prices_from_before_a_pending_price_was_set_never_fill_it(env):
    worker = TriggerWorker(env.sm, env.engine, env.cache, lambda: env.table, touch=True)
    login = await env.account()
    r = await env.order(login, OrderType.BUY_LIMIT, "0.1", price=D("1.07000"))
    env.tick("EURUSD", "1.07400", "1.07402")
    env.tick("EURUSD", "1.08000", "1.08002")
    await env.tx(env.engine.modify_order, login=login, ticket=r.order_ticket, price=D("1.07500"), sl=None, tp=None)
    await worker.process_symbol("EURUSD")
    assert (await env.get(Order, r.order_ticket)).state == OrderState.PLACED


async def test_prices_from_before_a_level_was_set_never_close_it(env):
    worker = TriggerWorker(env.sm, env.engine, env.cache, lambda: env.table, touch=True)
    login = await env.account()
    r = await env.order(login, BUY, "1")
    env.tick("EURUSD", "1.07400", "1.07402")
    env.tick("EURUSD", "1.08000", "1.08002")
    await env.tx(env.engine.modify_position, login=login, ticket=r.position_ticket, sl=D("1.07500"), tp=None)
    await worker.process_symbol("EURUSD")
    assert (await env.get(Position, r.position_ticket)).status == PositionStatus.OPEN


async def test_a_touch_waits_while_there_is_no_live_price(env):
    worker = TriggerWorker(env.sm, env.engine, env.cache, lambda: env.table, touch=True)
    login = await env.account()
    r = await env.order(login, BUY, "1", sl=D("1.07500"))
    await asyncio.sleep(1.2)
    env.tick("EURUSD", "1.07400", "1.07402")
    env.tick("EURUSD", "1.08000", "1.08002", status=QuoteStatus.STALE)
    await worker.process_symbol("EURUSD")
    assert (await env.get(Position, r.position_ticket)).status == PositionStatus.OPEN
    env.tick("EURUSD", "1.08000", "1.08002")
    await worker.process_symbol("EURUSD")
    assert (await env.get(Position, r.position_ticket)).price_close == D("1.07500")


async def test_nothing_triggers_on_a_suspect_price(env):
    login = await env.account()
    r = await env.order(login, BUY, "1", sl=D("1.07500"))
    env.tick("EURUSD", "0.10800", "0.10802", status=QuoteStatus.SUSPECT)  # a held spike
    await env.worker.process_symbol("EURUSD")
    assert (await env.get(Position, r.position_ticket)).status == PositionStatus.OPEN


async def test_client_close_racing_stop_loss_closes_exactly_once(env, monkeypatch):
    """Two client closes and the SL worker hit one position at once.

    Each close is paused AFTER it has read the position and BEFORE it writes, so
    all three really overlap (without the pause the first one finishes before the
    others start, and the test proves nothing). Correct locking makes the others
    wait on the account row until the first commits; then they see it closed.
    """
    login = await env.account()
    r = await env.order(login, BUY, "1", sl=D("1.07500"))
    env.tick("EURUSD", "1.07400", "1.07402")

    real_next = env.engine._next_deal_ticket

    async def slow_next(s):
        await asyncio.sleep(0.3)  # widen the window between "read position" and "write deal"
        return await real_next(s)

    monkeypatch.setattr(env.engine, "_next_deal_ticket", slow_next)

    async def client():
        try:
            return await env.tx(env.engine.close, login=login, ticket=r.position_ticket)
        except ApiError as exc:
            return exc.code

    results = await asyncio.gather(client(), env.worker.process_symbol("EURUSD"), client())
    async with env.sm() as s:
        outs = (await s.scalars(select(Deal).where(Deal.position_ticket == r.position_ticket,
                                                   Deal.entry == DealEntry.OUT))).all()
    assert len(outs) == 1, results  # exactly one close; the losers see POSITION_CLOSED (or find nothing to do)
    assert (await env.get(Position, r.position_ticket)).volume == 0


async def test_retrying_a_full_close_replays_instead_of_conflicting(env):
    """Before the fix: the retry computed volume from the now-0-lot position -> IDEMPOTENCY_CONFLICT."""
    login = await env.account()
    r = await env.order(login, BUY, "1")
    first = await env.tx(env.engine.close, login=login, ticket=r.position_ticket, client_request_id="close-1")
    again = await env.tx(env.engine.close, login=login, ticket=r.position_ticket, client_request_id="close-1")
    assert again.replay and again.order_ticket == first.order_ticket and again.profit == first.profit
    async with env.sm() as s:
        outs = (await s.scalars(select(Deal).where(Deal.position_ticket == r.position_ticket,
                                                   Deal.entry == DealEntry.OUT))).all()
    assert len(outs) == 1


def _set_enabled(env, symbol: str, group: str, enabled: bool) -> None:
    gid = env.gids[group]
    sp = env.table.get(gid, symbol)
    env.table._by_group[gid][symbol] = SymbolPricing(sp.instrument_id, sp.symbol, sp.description, sp.digits,
                                                      sp.markup_points, sp.min_spread_points, sp.stale_after_ms,
                                                      enabled=enabled, sort_order=sp.sort_order)


async def test_disabling_a_symbol_blocks_opening_but_not_closing_or_stops(env):
    """Before the fix: after disabling, the position could neither be closed nor stopped out by its SL."""
    login = await env.account()
    a = await env.order(login, BUY, "1", sl=D("1.07500"))
    b = await env.order(login, BUY, "1")
    pending = await env.order(login, OrderType.BUY_LIMIT, "1", price=D("1.07100"))
    _set_enabled(env, "EURUSD", "STANDARD-USD", False)
    try:
        assert (await _reject(env.order(login, BUY, "1"))).code == "SYMBOL_DISABLED"  # no new exposure
        mod = await env.tx(env.engine.modify_position, login=login, ticket=b.position_ticket, sl=D("1.07000"), tp=None)
        assert mod.sl == D("1.07000")  # protective edits still allowed
        assert (await env.tx(env.engine.close, login=login, ticket=b.position_ticket)).state == OrderState.FILLED
        env.tick("EURUSD", "1.07000", "1.07002")  # through a's SL AND through the pending's limit
        await env.worker.process_symbol("EURUSD")
        assert (await env.get(Position, a.position_ticket)).close_reason == TradeReason.SL
        assert (await env.get(Order, pending.order_ticket)).state == OrderState.PLACED  # not opened while disabled
        # the open position in the disabled symbol is still valued (account stays tradable elsewhere)
        assert env.engine.prices.display(env.gids["STANDARD-USD"], "EURUSD") is not None
    finally:
        _set_enabled(env, "EURUSD", "STANDARD-USD", True)


# ------------------------------------------------------------------ API
async def test_trading_api_end_to_end(env):
    market = MarketServices(cache=env.cache, pricing=lambda: env.table, prices=env.engine.prices,
                            hub=MarketDataHub(env.cache, lambda: env.table), default_group="STANDARD-USD",
                            rates=env.engine.rates, display_rates=env.engine.display_rates)
    app = create_app(market, sessionmaker=env.sm, redis=fakeredis.FakeAsyncRedis())
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        async def user():
            email = f"t-{uuid.uuid4().hex[:10]}@example.com"
            await c.post("/api/v1/auth/register", json={"email": email, "password": "trading-api-pw1", "phone": "+919800000000", "full_name": "T"})
            tok = (await c.post("/api/v1/auth/login", json={"email": email, "password": "trading-api-pw1"})).json()
            h = {"Authorization": f"Bearer {tok['access_token']}"}
            login = (await c.post("/api/v1/accounts", json={"account_type": "STANDARD"}, headers=h)).json()["login"]
            return h, login

        h, login = await user()
        await env.tx(ledger.deposit, login=login, amount_usd="5000", idempotency_key=uuid.uuid4().hex)
        r = await c.post(f"/api/v1/accounts/{login}/orders", headers=h,
                         json={"symbol": "EURUSD", "type": "BUY", "volume": "0.5", "client_request_id": "ui-1"})
        assert r.status_code == 201 and r.json()["price"] == "1.08007", r.text
        ticket = r.json()["position_ticket"]
        poss = (await c.get(f"/api/v1/accounts/{login}/positions", headers=h)).json()
        assert [(p["ticket"], p["price_current"], p["profit"]) for p in poss] == [(ticket, "1.07995", "-6.00")]
        bad = await c.post(f"/api/v1/accounts/{login}/orders", headers=h,
                           json={"symbol": "EURUSD", "type": "BUY", "volume": "500"})
        assert bad.status_code == 422 and bad.json()["error"] == "VOLUME_TOO_LARGE"
        hist = (await c.get(f"/api/v1/accounts/{login}/orders?active=false", headers=h)).json()
        assert [o["state"] for o in hist] == ["REJECTED", "FILLED"]  # rejections are visible to the client
        closed = await c.post(f"/api/v1/accounts/{login}/positions/{ticket}/close", headers=h, json={})
        assert closed.status_code == 200 and closed.json()["profit"] == "-6.00"
        deals = (await c.get(f"/api/v1/accounts/{login}/deals", headers=h)).json()
        assert [d["entry"] for d in deals] == ["OUT", "IN"]

        h2, _ = await user()  # someone else
        assert (await c.post(f"/api/v1/accounts/{login}/positions/{ticket}/close", headers=h2,
                             json={})).status_code == 404
        assert (await c.get(f"/api/v1/accounts/{login}/positions", headers=h2)).status_code == 404
