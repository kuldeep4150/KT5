"""Housekeeping process:  python -m app.maintenance   (run ONE instance; --once for a single pass)

Every `maintenance_interval_s` (hourly):
* checks the books: account balances against the ledger, and every journal entry balanced
* deletes expired refresh tokens
* deletes raw ticks older than `tick_retention_days` (0 = keep forever)

It never changes money: a failed ledger check is logged as CRITICAL for a person to act on.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.core.heartbeat import beat
from app.core.lifecycle import run_service
from app.services.auth import purge_refresh_tokens

log = logging.getLogger("kt5.maintenance")

_UNBALANCED = text(
    "SELECT count(*) FROM (SELECT entry_id FROM journal_lines GROUP BY entry_id, currency "
    "HAVING sum(debit) <> sum(credit)) u")
# oldest ids first, so this walks the primary key and needs no index on received_at
_PURGE_TICKS = text(
    "DELETE FROM ticks WHERE id IN (SELECT id FROM ticks ORDER BY id LIMIT :n) AND received_at < :cutoff")


@dataclass(frozen=True, slots=True)
class Report:
    drifted_accounts: int
    unbalanced_entries: int
    tokens_deleted: int
    ticks_deleted: int

    @property
    def books_ok(self) -> bool:
        return not self.drifted_accounts and not self.unbalanced_entries


async def check_books(sm: async_sessionmaker) -> tuple[int, int]:
    async with sm() as s:
        drift = await s.scalar(text("SELECT count(*) FROM v_account_balance_drift"))
        unbalanced = await s.scalar(_UNBALANCED)
    return int(drift or 0), int(unbalanced or 0)


async def purge_ticks(sm: async_sessionmaker, retention_days: int, *, batch: int = 5000) -> int:
    """Delete old ticks in short transactions, so the gateway's inserts are never held up."""
    if retention_days <= 0:
        return 0
    cutoff = datetime.now(UTC) - timedelta(days=retention_days)
    total = 0
    while True:
        async with sm() as s, s.begin():
            n = (await s.execute(_PURGE_TICKS, {"n": batch, "cutoff": cutoff})).rowcount
        total += n
        beat("maintenance")  # a first purge of a large table takes longer than the health check allows
        if n < batch:
            return total


async def run_once(sm: async_sessionmaker, *, retention_days: int) -> Report:
    drift, unbalanced = await check_books(sm)
    if drift or unbalanced:
        log.critical("LEDGER CHECK FAILED: %d accounts disagree with the ledger, %d unbalanced journal entries",
                     drift, unbalanced)
    async with sm() as s, s.begin():
        tokens = await purge_refresh_tokens(s)
    ticks = await purge_ticks(sm, retention_days)
    report = Report(drift, unbalanced, tokens, ticks)
    log.info("books %s; deleted %d expired tokens, %d old ticks",
             "OK" if report.books_ok else "WRONG", tokens, ticks)
    return report


async def run(sm: async_sessionmaker, *, interval_s: int, retention_days: int, beat_s: float = 10) -> None:
    loop = asyncio.get_running_loop()
    next_run = loop.time()
    while True:
        beat("maintenance")
        if loop.time() >= next_run:
            try:
                await run_once(sm, retention_days=retention_days)
                next_run = loop.time() + interval_s
            except Exception:
                log.exception("maintenance pass failed; retrying in a minute")
                next_run = loop.time() + 60
        await asyncio.sleep(beat_s)


async def main(once: bool) -> int:
    from app.core.config import get_settings
    from app.db.session import SessionLocal, engine

    st = get_settings()
    try:
        if once:
            report = await run_once(SessionLocal, retention_days=st.tick_retention_days)
            return 0 if report.books_ok else 2
        await run(SessionLocal, interval_s=st.maintenance_interval_s, retention_days=st.tick_retention_days)
        return 0
    finally:
        await engine.dispose()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    p = argparse.ArgumentParser(prog="python -m app.maintenance")
    p.add_argument("--once", action="store_true", help="one pass; exit code 2 if the ledger check fails")
    args = p.parse_args()
    sys.exit(run_service(lambda: main(args.once)))
