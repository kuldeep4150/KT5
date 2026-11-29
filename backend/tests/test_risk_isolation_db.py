"""One account the risk engine can't process must not stop it protecting all the others."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import select, text, update

from app.core import heartbeat
from app.models import Instrument, Position, SwapCharge
from app.models.enums import PositionStatus, SwapMode
from app.risk import worker
from app.risk.service import RiskService
from tests.test_engine_db import BUY, env  # noqa: F401  (fixture)

DSN = os.environ.get("KT5_TEST_DATABASE_URL")
pytestmark = [pytest.mark.db, pytest.mark.skipif(not DSN, reason="KT5_TEST_DATABASE_URL not set")]
D = Decimal


@pytest.fixture
async def pair(env):  # noqa: F811
    """A "bad" account (lower login, so processed first) and a healthy one deep in stop-out."""
    bad = await env.account(deposit="1500")
    good = await env.account(deposit="1500")
    opened = {}
    for login in (bad, good):
        opened[login] = (await env.order(login, BUY, "1")).position_ticket
    yield bad, good, opened
    env.tick("EURUSD", "1.08000", "1.08002")
    for login, ticket in opened.items():
        async with env.sm() as s:
            still = (await s.get(Position, ticket)).status == PositionStatus.OPEN
        if still:
            await env.tx(env.engine.close, login=login, ticket=ticket)


def _poison(monkeypatch, risk: RiskService, method: str, bad: int, *, break_transaction: bool = False) -> None:
    """Make `method` fail for the bad account only (optionally leaving its DB transaction aborted)."""
    real = getattr(risk, method)

    async def failing(*args, **kwargs):
        first = args[0]
        login = args[1].login if method == "evaluate" else first
        if login == bad:
            if break_transaction:
                await first.execute(text("SELECT 1 / 0"))
            raise RuntimeError("corrupt account")
        return await real(*args, **kwargs)

    monkeypatch.setattr(risk, method, failing)


async def _status(e, ticket: int) -> PositionStatus:
    return (await e.get(Position, ticket)).status


@pytest.mark.parametrize(("method", "broken_tx"), [("evaluate", False), ("evaluate", True), ("check_account", False),
                                                   ("stop_out", False)])
async def test_stop_out_still_reaches_other_accounts(env, pair, monkeypatch, method, broken_tx):  # noqa: F811
    bad, good, opened = pair
    risk = RiskService(env.sm, env.engine)
    _poison(monkeypatch, risk, method, bad, break_transaction=broken_tx)
    env.tick("EURUSD", "1.06900", "1.06902")  # both far below stop-out
    stats = await risk.run_once()
    assert await _status(env, opened[good]) == PositionStatus.CLOSED
    # failing only to record the margin call must not spare the bad account its stop-out
    expected = PositionStatus.CLOSED if method == "check_account" else PositionStatus.OPEN
    assert await _status(env, opened[bad]) == expected
    assert stats["failed"] >= 1


async def test_a_failing_negative_balance_settlement_does_not_stop_the_pass(env, pair, monkeypatch):  # noqa: F811
    bad, good, opened = pair
    risk = RiskService(env.sm, env.engine)

    async def negatives(s):
        return [bad]

    monkeypatch.setattr(risk, "negative_without_positions", negatives)
    _poison(monkeypatch, risk, "settle_negative_balance", bad)
    env.tick("EURUSD", "1.06900", "1.06902")
    stats = await risk.run_once()
    assert await _status(env, opened[good]) == PositionStatus.CLOSED and stats["failed"] >= 1


async def test_margin_repricing_and_swaps_skip_only_the_failing_account(env, pair, monkeypatch):  # noqa: F811
    bad, good, opened = pair
    risk = RiskService(env.sm, env.engine)
    from app.services import ledger

    real_lock = ledger.lock_account

    async def lock(s, login):
        if login == bad:
            raise RuntimeError("corrupt account")
        return await real_lock(s, login)

    async with env.sm() as s:
        before = (await s.execute(select(Instrument.swap_mode, Instrument.swap_long)
                                  .where(Instrument.symbol == "EURUSD"))).one()
    async with env.sm() as s, s.begin():
        await s.execute(update(Instrument).where(Instrument.symbol == "EURUSD")
                        .values(swap_mode=SwapMode.POINTS, swap_long=D("-10")))
        await s.execute(update(Position).where(Position.ticket.in_(list(opened.values())))
                        .values(opened_at=datetime.now(UTC) - timedelta(days=1), margin=D("1.00")))
    monkeypatch.setattr(ledger, "lock_account", lock)
    day = date(2027, 4, 5)  # a Monday
    try:
        await risk.recalc_margins()
        await risk.rollover(day)
        assert (await env.get(Position, opened[good])).margin > 1
        assert (await env.get(Position, opened[bad])).margin == 1
        async with env.sm() as s:
            assert await s.get(SwapCharge, (opened[good], day)) is not None
            assert await s.get(SwapCharge, (opened[bad], day)) is None
        assert risk.failures >= 2
    finally:
        monkeypatch.setattr(ledger, "lock_account", real_lock)
        async with env.sm() as s, s.begin():
            await s.execute(update(Instrument).where(Instrument.symbol == "EURUSD")
                            .values(swap_mode=before[0], swap_long=before[1]))


async def test_a_permanently_failing_account_is_not_logged_on_every_pass(env, pair, monkeypatch, caplog):  # noqa: F811
    bad, _, _ = pair
    risk = RiskService(env.sm, env.engine)
    _poison(monkeypatch, risk, "evaluate", bad)
    with caplog.at_level(logging.ERROR, logger="app.risk.service"):
        for _ in range(3):
            await risk.run_once()
    assert sum(str(bad) in r.getMessage() for r in caplog.records) == 1


# ------------------------------------------------------------------ the worker
class _Fake:
    def __init__(self, *, fail_accounts: bool) -> None:
        self.failures, self.calls, self.fail_accounts = 0, [], fail_accounts

    async def run_once(self):
        self.calls.append("pass")
        self.failures += int(self.fail_accounts)
        return {"stop_outs": 0, "failed": int(self.fail_accounts)}

    async def recalc_margins(self):
        self.calls.append("margins")
        return 0

    async def run_due_rollovers(self):
        self.calls.append("swaps")
        return 0


@pytest.mark.parametrize("failing", [True, False])
async def test_worker_runs_every_job_but_is_only_healthy_without_failures(tmp_path, monkeypatch, failing):
    monkeypatch.setenv(heartbeat.ENV, str(tmp_path))
    fake = _Fake(fail_accounts=failing)
    task = asyncio.create_task(worker.run(fake, interval_ms=10))
    await asyncio.sleep(0.1)
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task
    assert {"pass", "margins", "swaps"} <= set(fake.calls)
    assert (heartbeat.age_s("risk") is None) == failing
