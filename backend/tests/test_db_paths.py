"""Phase B/C code paths that write to or read from Postgres, run against a real database.

    KT5_TEST_DATABASE_URL=postgresql://kt5:kt5@localhost:5432/kt5 pytest -m db
"""

from __future__ import annotations

import asyncio
import os
import uuid
from decimal import Decimal

import pytest
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.gateway.auth import generate_api_key, hash_api_key
from app.gateway.registry import load_instruments
from app.gateway.sinks import DbHealthStore, DbTickStore
from app.market.pricing import load_pricing
from app.market.quote import Quote
from app.models import AccountGroup, BridgeEvent, BridgeSource, GroupSymbol, Instrument, Tick
from app.models.enums import BridgeEventType, BridgeStatus

DSN = os.environ.get("KT5_TEST_DATABASE_URL")
pytestmark = [pytest.mark.db, pytest.mark.skipif(not DSN, reason="KT5_TEST_DATABASE_URL not set")]
NOW = 1_764_300_000_000


@pytest.fixture
async def sm():
    url = (DSN or "").replace("postgresql://", "postgresql+asyncpg://", 1)
    engine = create_async_engine(url)
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


async def test_gateway_loads_seeded_instruments_with_spike_settings(sm):
    by_symbol = {i.symbol: i for i in await load_instruments(sm)}
    assert set(by_symbol) >= {"EURUSD", "GBPUSD", "USDJPY", "USDCHF", "USDCAD", "AUDUSD", "NZDUSD", "XAUUSD"}
    eur, xau = by_symbol["EURUSD"], by_symbol["XAUUSD"]
    assert (eur.digits, eur.point, eur.contract_size) == (5, Decimal("0.00001"), Decimal("100000"))
    assert (xau.digits, xau.contract_size, xau.max_tick_jump_pct) == (2, Decimal("100"), Decimal("2"))
    assert eur.spike_confirm_ticks == 3 and eur.stale_after_ms == 3000


async def test_pricing_table_applies_group_overrides(sm):
    async with sm() as s:
        cent = await s.scalar(select(AccountGroup).where(AccountGroup.name == "CENT-USC"))
        std = await s.scalar(select(AccountGroup).where(AccountGroup.name == "STANDARD-USD"))
        eur = await s.scalar(select(Instrument).where(Instrument.symbol == "EURUSD"))
        gbp = await s.scalar(select(Instrument).where(Instrument.symbol == "GBPUSD"))
    try:
        async with sm() as s, s.begin():
            s.add_all([GroupSymbol(group_id=cent.id, instrument_id=eur.id, enabled=True, spread_markup_points=7),
                       GroupSymbol(group_id=cent.id, instrument_id=gbp.id, enabled=False)])
        t = await load_pricing(sm)
        assert t.get(cent.id, "EURUSD").markup_points == 7  # override
        assert t.get(std.id, "EURUSD").markup_points == 0  # instrument default
        assert not t.get(cent.id, "GBPUSD").enabled
        assert "GBPUSD" not in [p.symbol for p in t.symbols(cent.id)]
        assert [p.symbol for p in t.symbols(std.id)][:2] == ["EURUSD", "GBPUSD"]  # sort_order
        assert t.group_id("CENT-USC") == cent.id and t.stale_after_ms("XAUUSD") == 3000
    finally:
        async with sm() as s, s.begin():
            await s.execute(delete(GroupSymbol).where(GroupSymbol.group_id == cent.id))


async def _source(sm) -> tuple[int, str]:
    key = generate_api_key()
    async with sm() as s, s.begin():
        src = BridgeSource(name=f"feed-{uuid.uuid4().hex[:8]}", api_key_hash=hash_api_key(key),
                           allowed_cidr="127.0.0.0/8", status=BridgeStatus.DISCONNECTED)
        s.add(src)
        await s.flush()
        return src.id, key


async def test_bridge_auth_health_and_events_persist(sm):
    sid, key = await _source(sm)
    async with sm() as s:
        name = (await s.get(BridgeSource, sid)).name
    health = DbHealthStore(sm)
    assert (await health.authenticate(name, key, "127.0.0.1")).id == sid
    assert await health.authenticate(name, key + "x", "127.0.0.1") is None  # bad key
    assert await health.authenticate(name, key, "10.1.2.3") is None  # outside allowed CIDR (asyncpg CIDR type)
    assert await health.authenticate("no-such-feed", key, "127.0.0.1") is None

    health.connected(sid, NOW, {"server": "sim", "session": NOW})
    health.activity(sid, 42, NOW + 10, NOW + 20)
    health.event(sid, BridgeEventType.SPIKE_HELD, details={"symbol": "EURUSD"})  # 0003 enum value
    await health.drain()

    async with sm() as s:
        src = await s.get(BridgeSource, sid)
        assert src.status == BridgeStatus.CONNECTED and src.last_sequence == 42
        assert src.terminal_info["server"] == "sim"
        types = {e.event_type for e in (await s.scalars(select(BridgeEvent)
                                                         .where(BridgeEvent.source_id == sid))).all()}
    assert {BridgeEventType.AUTH_FAILED, BridgeEventType.CONNECT, BridgeEventType.SPIKE_HELD} <= types


async def test_tick_store_batches_into_postgres(sm):
    sid, _ = await _source(sm)
    async with sm() as s:
        eur = await s.scalar(select(Instrument).where(Instrument.symbol == "EURUSD"))
    store = DbTickStore(sm, batch=100, interval_ms=50, queue_max=1000)
    task = asyncio.create_task(store.run())
    seq0 = int(uuid.uuid4().int % 10**12) * 1000
    store.enqueue(sid, [Quote(eur.id, "EURUSD", Decimal("1.08123"), Decimal("1.08125"), None, None,
                              NOW + i, NOW + i + 2, seq0 + i) for i in range(250)])
    try:
        async with asyncio.timeout(5):
            while True:
                async with sm() as s:
                    rows = (await s.scalars(select(Tick).where(Tick.source_id == sid))).all()
                if len(rows) == 250:
                    break
                await asyncio.sleep(0.05)
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    assert store.dropped == 0
    assert {r.bid for r in rows} == {Decimal("1.08123")} and sorted(r.sequence for r in rows)[0] == seq0
