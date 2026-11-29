"""Regression tests from the Phase H review (chart history and bar storage), on real PostgreSQL."""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from app.gateway.bars import BarAggregator
from app.models import Bar
from tests.test_charts_db import _client, _q, clean_bars  # noqa: F401  (fixture)
from tests.test_engine_db import env  # noqa: F401  (fixture)

DSN = os.environ.get("KT5_TEST_DATABASE_URL")
pytestmark = [pytest.mark.db, pytest.mark.skipif(not DSN, reason="KT5_TEST_DATABASE_URL not set")]


async def _bars(e, query: str) -> list[dict]:
    async with _client(e) as c:
        r = await c.get(f"/api/v1/market/bars?{query}")
        assert r.status_code == 200, r.text
        return r.json()["bars"]


async def test_history_survives_a_weekend_gap(env, clean_bars):  # noqa: F811
    """Friday's bars must still show on Monday: `limit` counts bars, not minutes of wall time."""
    iid, _ = clean_bars
    friday = datetime(2020, 3, 6, 20, 0, tzinfo=UTC)
    agg = BarAggregator(env.sm, {iid: 3})
    for i in range(30):
        agg.on_quotes([_q(iid, "107.100", friday + timedelta(minutes=i))])
    await agg.flush()
    monday = int(datetime(2020, 3, 9, 0, 5, tzinfo=UTC).timestamp())
    assert len(await _bars(env, f"symbol=USDJPY&tf=M1&limit=20&to={monday}")) == 20
    assert len(await _bars(env, f"symbol=USDJPY&tf=M5&limit=100&to={monday}")) == 6


async def test_oldest_rolled_up_bar_is_complete(env, clean_bars):  # noqa: F811
    iid, t = clean_bars  # 10:00
    agg = BarAggregator(env.sm, {iid: 3})
    # first 5-minute bucket opens at 107.000; only 2 of its minutes fall inside a naive row/time window
    for minute, px in [(0, "107.000"), (4, "107.500"), (10, "108.000")]:
        agg.on_quotes([_q(iid, px, t + timedelta(minutes=minute))])
    await agg.flush()
    end = int((t + timedelta(minutes=11)).timestamp())
    bars = await _bars(env, f"symbol=USDJPY&tf=M5&limit=2&to={end}")
    assert [(b["o"], b["c"]) for b in bars] == [("107.000", "107.500"), ("108.000", "108.000")]


@pytest.mark.parametrize("to", ["99999999999999999999", "-99999999999", "-1"])
async def test_absurd_paging_value_is_a_clean_422(env, to):  # noqa: F811
    async with _client(env) as c:
        assert (await c.get(f"/api/v1/market/bars?symbol=EURUSD&to={to}")).status_code == 422


async def test_failed_flush_loses_no_bars(env, clean_bars):  # noqa: F811
    iid, t = clean_bars
    agg = BarAggregator(env.sm, {iid: 3})
    agg.on_quotes([_q(iid, "107.100", t)])
    agg.on_quotes([_q(iid, "107.200", t + timedelta(minutes=1))])  # closes the first bar

    class Down:
        def __call__(self):
            raise ConnectionError("database down")

    agg.sm = Down()
    with pytest.raises(ConnectionError):
        await agg.flush()
    agg.on_quotes([_q(iid, "107.900", t + timedelta(minutes=1, seconds=30))])
    agg.sm = env.sm
    await agg.flush()
    async with env.sm() as s:
        rows = (await s.scalars(select(Bar).where(Bar.instrument_id == iid, Bar.open_time >= t,
                                                  Bar.open_time < t + timedelta(hours=1))
                                .order_by(Bar.open_time))).all()
    assert [(str(r.open)[:7], str(r.close)[:7]) for r in rows] == [("107.100", "107.100"), ("107.200", "107.900")]


async def test_long_outage_backlog_is_written_in_chunks(env, clean_bars):  # noqa: F811
    """More bars than one INSERT can carry (asyncpg allows 32767 parameters)."""
    iid, t = clean_bars
    agg = BarAggregator(env.sm, {iid: 3})
    agg.on_quotes([_q(iid, "107.100", t + timedelta(minutes=i)) for i in range(4500)])
    assert await agg.flush() == 4500
