"""The size of one lot follows the MT5 feed's contract size (a cent lot stays 0.01 of it),
but never changes under open positions or pending orders."""

from __future__ import annotations

import asyncio
import os
from decimal import Decimal

import pytest
from sqlalchemy import select, text

from app.gateway.contracts import ContractSizeSync
from app.gateway.registry import InstrumentRegistry, load_instruments
from app.models import Instrument, Position
from app.models.enums import AccountType, OrderType
from tests.test_engine_db import BUY, env  # noqa: F401  (fixture)

DSN = os.environ.get("KT5_TEST_DATABASE_URL")
pytestmark = [pytest.mark.db, pytest.mark.skipif(not DSN, reason="KT5_TEST_DATABASE_URL not set")]
D = Decimal


class Feed:
    def __init__(self, e, sync: ContractSizeSync, source_id: int, iid: int) -> None:
        self.e, self.sync, self.source_id, self.iid = e, sync, source_id, iid

    async def size(self) -> Decimal:
        async with self.e.sm() as s:
            return await s.scalar(select(Instrument.contract_size).where(Instrument.id == self.iid))

    async def report(self, value: str) -> None:
        self.sync.offer(self.source_id, self.iid, D(value))
        await self.sync.apply_pending()


@pytest.fixture
async def feed(env):  # noqa: F811
    async with env.sm() as s, s.begin():
        iid = await s.scalar(select(Instrument.id).where(Instrument.symbol == "EURUSD"))
        source_id = await s.scalar(text(
            "INSERT INTO bridge_sources (name, api_key_hash, status) VALUES "
            "('contracts-' || gen_random_uuid(), repeat('x', 64), 'DISCONNECTED') RETURNING id"))
        # other tests leave EURUSD positions open on the shared database: park them for this test
        await s.execute(text("UPDATE positions SET status = 'CLOSED', volume = 0, closed_at = now(), price_close = 1 "
                             "WHERE instrument_id = :i AND status = 'OPEN'"), {"i": iid})
        await s.execute(text("UPDATE orders SET state = 'CANCELED' WHERE instrument_id = :i AND state = 'PLACED'"),
                        {"i": iid})
    registry = InstrumentRegistry(await load_instruments(env.sm))
    f = Feed(env, ContractSizeSync(env.sm, registry), source_id, iid)
    f.registry = registry
    yield f
    async with env.sm() as s, s.begin():
        await s.execute(text("UPDATE instruments SET contract_size = 100000 WHERE id = :i"), {"i": iid})


async def test_idle_symbol_takes_the_feeds_contract_size(env, feed):  # noqa: F811
    await feed.report("10000")
    assert await feed.size() == 10000
    assert feed.registry.by_source("EURUSD").contract_size == 10000
    assert feed.sync.pending == {}
    async with env.sm() as s:
        row = (await s.execute(text("SELECT actor_type, before, after FROM audit_log WHERE entity_id = 'EURUSD' "
                                    "AND action = 'instrument.contract_size_from_feed' ORDER BY id DESC LIMIT 1"))).one()
    assert row.actor_type == "SYSTEM" and D(row.before["contract_size"]) == 100000
    assert D(row.after["contract_size"]) == 10000
    std, cent = await env.account(), await env.account(AccountType.CENT, deposit="200")
    a = await env.order(std, BUY, "1")  # 10,000 EUR
    b = await env.order(cent, BUY, "1")  # 100 EUR
    assert (await env.get(Position, a.position_ticket)).margin == D("108.00")
    assert (await env.get(Position, b.position_ticket)).margin == D("108.00")  # 1.08001 USD in cents
    for login, r in ((std, a), (cent, b)):
        await env.tx(env.engine.close, login=login, ticket=r.position_ticket)


@pytest.mark.parametrize("holding", ["position", "cent position", "pending order"])
async def test_change_waits_until_nothing_is_open(env, feed, holding):  # noqa: F811
    kind = AccountType.CENT if holding.startswith("cent") else AccountType.STANDARD
    login = await env.account(kind, deposit="5000")
    if holding == "pending order":
        r = await env.order(login, OrderType.BUY_LIMIT, "0.1", price=D("1.07000"))
    else:
        r = await env.order(login, BUY, "0.1")
    await feed.report("10000")
    assert await feed.size() == 100000 and feed.sync.pending == {feed.iid: (feed.source_id, D("10000"))}
    if holding == "pending order":
        await env.tx(env.engine.cancel_order, login=login, ticket=r.order_ticket)
    else:
        await env.tx(env.engine.close, login=login, ticket=r.position_ticket)
    await feed.sync.apply_pending()  # the periodic retry: the bridge only sends specs when it connects
    assert await feed.size() == 10000 and feed.sync.pending == {}


async def test_order_in_flight_cannot_straddle_a_change(env, feed, monkeypatch):  # noqa: F811
    """The order has read the old contract size but not yet written anything."""
    login = await env.account()
    real = env.engine._replay

    async def slow(*a, **kw):
        await asyncio.sleep(0.5)
        return await real(*a, **kw)

    monkeypatch.setattr(env.engine, "_replay", slow)

    async def change():
        await asyncio.sleep(0.2)
        await feed.report("10000")

    r, _ = await asyncio.gather(env.order(login, BUY, "1"), change())
    assert await feed.size() == 100000, "contract size changed under a position opened with the old one"
    assert (await env.get(Position, r.position_ticket)).margin == D("1080.01")
    await env.tx(env.engine.close, login=login, ticket=r.position_ticket)


@pytest.mark.parametrize("bad", ["0", "-100000", "100000000", "0.000000001"])
async def test_implausible_sizes_are_ignored(env, feed, bad):  # noqa: F811
    await feed.report(bad)
    assert await feed.size() == 100000 and feed.sync.pending == {}


async def test_a_later_matching_report_cancels_a_waiting_change(env, feed):  # noqa: F811
    login = await env.account()
    r = await env.order(login, BUY, "0.1")
    await feed.report("10000")
    await feed.report("100000")
    await env.tx(env.engine.close, login=login, ticket=r.position_ticket)
    await feed.sync.apply_pending()
    assert await feed.size() == 100000 and feed.sync.pending == {}
