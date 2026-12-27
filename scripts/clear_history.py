"""Deletes the trading and money HISTORY of this KT5 server and keeps every client and every client's funds.

    py scripts/clear_history.py        (use 'Clear history.cmd')

Kept:    users, trading accounts, wallets, groups, symbols, settings, price alerts, charts data.
         Every account's balance and credit and every wallet's deposit and credit stay exactly as they are:
         each is re-posted as ONE "Opening balance" ledger entry.
Deleted: all ledger entries, orders, positions, deals, swap charges, deposit and withdrawal requests,
         risk events, the audit log and support chats.

It refuses to run while any position is open or any pending order is waiting. KT5 programs are stopped
while it works and started again at the end. This cannot be undone (the daily backup in C:\\KT5-backups is
the only way back).
"""
from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import time
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

ZERO = "--zero" in sys.argv   # also set every balance and credit to zero

# tables whose triggers stop deletes / direct balance changes (migration 0001)
GUARDED = ("journal_entries", "journal_lines", "deals", "position_events", "risk_events", "audit_log",
           "swap_charges", "trading_accounts")
# deleted in this order (children first)
DELETE = ("swap_charges", "position_events", "risk_events", "deals", "orders", "positions",
          "deposit_requests", "withdrawal_requests", "journal_lines", "journal_entries",
          "support_messages", "support_threads", "audit_log")


async def work() -> int:
    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import create_async_engine

    engine = create_async_engine(os.environ["KT5_DATABASE_URL"])
    try:
        async with engine.connect() as c:
            open_pos = await c.scalar(text("SELECT count(*) FROM positions WHERE status = 'OPEN'"))
            placed = await c.scalar(text("SELECT count(*) FROM orders WHERE state = 'PLACED'"))
            if open_pos or placed:
                print(f"STOPPED: {open_pos} open position(s) and {placed} pending order(s) exist.")
                print("Close them first (Admin > Positions), then run this again. Nothing was changed.")
                return 1
            accounts = (await c.execute(text(
                "SELECT login, currency, balance, credit FROM trading_accounts ORDER BY login"))).all()
            wallets = (await c.execute(text(
                "SELECT w.number, "
                "COALESCE(SUM(CASE WHEN la.purpose = 'CLIENT_WALLET' THEN b.balance END), 0) AS deposit, "
                "COALESCE(SUM(CASE WHEN la.purpose = 'WALLET_CREDIT' THEN b.balance END), 0) AS credit "
                "FROM wallets w JOIN ledger_accounts la ON la.wallet_number = w.number "
                "JOIN v_ledger_account_balances b ON b.id = la.id GROUP BY w.number ORDER BY w.number"))).all()
            cents = [r.login for r in (await c.execute(text(
                "SELECT login FROM trading_accounts WHERE account_type = 'CENT' ORDER BY login"))).all()]
            counts = {t: await c.scalar(text(f"SELECT count(*) FROM {t}")) for t in DELETE}
        if ZERO:
            print("\nALL FUNDS WILL BE SET TO ZERO. Clients (logins, profiles, accounts, wallets) stay.")
            print(f"Cent accounts to be DELETED: {', '.join(map(str, cents)) or 'none'}")
            print("Money being wiped:")
            print(f"  accounts: " + (", ".join(f"{a.login} {a.balance} + credit {a.credit} {a.currency}"
                                              for a in accounts if a.balance or a.credit) or "none"))
            print(f"  wallets: " + (", ".join(f"#{w.number} deposit {w.deposit} + credit {w.credit} USD"
                                             for w in wallets if w.deposit or w.credit) or "none"))
        if not ZERO:
            print("\nKEPT (re-posted as one opening entry each):")
            print(f"  {len(accounts)} trading accounts: " + ", ".join(
                f"{a.login} {a.balance} + credit {a.credit} {a.currency}" for a in accounts if a.balance or a.credit) or "none")
            print(f"  {len(wallets)} wallets: " + ", ".join(
                f"#{w.number} deposit {w.deposit} + credit {w.credit} USD" for w in wallets if w.deposit or w.credit))
        print("\nTO BE DELETED (rows):")
        for t, n in counts.items():
            print(f"  {t}: {n}")
        print("\nThis cannot be undone. Type DELETE (capital letters) and press Enter to go ahead:")
        if input("> ").strip() != "DELETE":
            print("Cancelled. Nothing was changed.")
            return 1
        async with engine.begin() as c:
            for t in GUARDED:
                await c.exec_driver_sql(f"ALTER TABLE {t} DISABLE TRIGGER USER")
            # orders and positions point at each other, so they are emptied together in one statement
            await c.exec_driver_sql("TRUNCATE swap_charges, position_events, risk_events, deals, orders, positions")
            for t in DELETE:
                if t not in ("swap_charges", "position_events", "risk_events", "deals", "orders", "positions"):
                    await c.exec_driver_sql(f"DELETE FROM {t}")
            await c.exec_driver_sql("UPDATE trading_accounts SET balance = 0, credit = 0")
            if ZERO and cents:  # their ledger accounts first, then the accounts: nothing else points at them now
                await c.exec_driver_sql(
                    "DELETE FROM ledger_accounts WHERE trading_account_login IN "
                    "(SELECT login FROM trading_accounts WHERE account_type = 'CENT')")
                await c.exec_driver_sql("DELETE FROM trading_accounts WHERE account_type = 'CENT'")
            for t in GUARDED:
                await c.exec_driver_sql(f"ALTER TABLE {t} ENABLE TRIGGER USER")

            async def house(purpose: str, currency: str) -> int:
                row = (await c.execute(text(
                    "SELECT id FROM ledger_accounts WHERE purpose = :p AND currency = :c "
                    "AND trading_account_login IS NULL AND wallet_number IS NULL"),
                    {"p": purpose, "c": currency})).first()
                if row is None:
                    raise RuntimeError(f"house ledger {purpose}/{currency} is missing")
                return row.id

            async def post(kind: str, key: str, login: int | None, house_id: int, mine: int,
                           currency: str, amount: Decimal) -> None:
                # amount > 0: the house owes the client (house debit, client credit); < 0: the other way round
                entry = await c.scalar(text(
                    "INSERT INTO journal_entries (entry_type, trading_account_login, reference_type, reference_id, "
                    "idempotency_key, description) VALUES (:k, :l, 'OPENING', :key, :key, 'Opening balance') "
                    "RETURNING id"), {"k": kind, "l": login, "key": key})
                a = abs(amount)
                dr, cr = (house_id, mine) if amount > 0 else (mine, house_id)
                for ledger_id, debit, credit in ((dr, a, 0), (cr, 0, a)):
                    await c.execute(text(
                        "INSERT INTO journal_lines (entry_id, ledger_account_id, currency, debit, credit) "
                        "VALUES (:e, :l, :c, :d, :cr)"),
                        {"e": entry, "l": ledger_id, "c": currency, "d": debit, "cr": credit})

            for a in ([] if ZERO else accounts):
                for purpose, amount, kind, house_purpose in (
                        ("CLIENT_BALANCE", a.balance, "ADJUSTMENT", "HOUSE_CASH"),
                        ("CLIENT_CREDIT", a.credit, "CREDIT_IN", "HOUSE_CREDIT_FACILITY")):
                    if not amount:
                        continue
                    mine = await c.scalar(text(
                        "SELECT id FROM ledger_accounts WHERE trading_account_login = :l AND purpose = :p"),
                        {"l": a.login, "p": purpose})
                    await post(kind, f"opening:{a.login}:{purpose}", a.login,
                               await house(house_purpose, a.currency), mine, a.currency, Decimal(amount))
            for w in ([] if ZERO else wallets):
                for purpose, amount, kind, house_purpose in (
                        ("CLIENT_WALLET", w.deposit, "DEPOSIT", "HOUSE_CASH"),
                        ("WALLET_CREDIT", w.credit, "CREDIT_IN", "HOUSE_CREDIT_FACILITY")):
                    if not amount:
                        continue
                    mine = await c.scalar(text(
                        "SELECT id FROM ledger_accounts WHERE wallet_number = :n AND purpose = :p"),
                        {"n": w.number, "p": purpose})
                    await post(kind, f"opening:wallet{w.number}:{purpose}", None,
                               await house(house_purpose, "USD"), mine, "USD", Decimal(amount))
        async with engine.connect() as c:  # check that nothing moved
            drift = await c.scalar(text("SELECT count(*) FROM v_account_balance_drift"))
            now = (await c.execute(text("SELECT login, balance, credit FROM trading_accounts ORDER BY login"))).all()
            wal = (await c.execute(text(
                "SELECT la.wallet_number AS number, "
                "COALESCE(SUM(CASE WHEN la.purpose = 'CLIENT_WALLET' THEN b.balance END), 0) AS deposit, "
                "COALESCE(SUM(CASE WHEN la.purpose = 'WALLET_CREDIT' THEN b.balance END), 0) AS credit "
                "FROM ledger_accounts la JOIN v_ledger_account_balances b ON b.id = la.id "
                "WHERE la.wallet_number IS NOT NULL GROUP BY la.wallet_number ORDER BY la.wallet_number"))).all()
        if ZERO:
            same = (all(not r.balance and not r.credit for r in now)
                    and all(not r.deposit and not r.credit for r in wal) and drift == 0)
        else:
            same = ([(a.login, a.balance, a.credit) for a in accounts] == [(r.login, r.balance, r.credit) for r in now]
                    and [(w.number, w.deposit, w.credit) for w in wallets] == [(r.number, r.deposit, r.credit) for r in wal]
                    and drift == 0)
        print(("\nSUCCESS: history deleted, every balance is zero, clients kept." if ZERO else
               "\nSUCCESS: history deleted, every balance is the same as before.") if same else
              "\nWARNING: the balances after the clean-up do not match the ones before. Do not use the "
              "platform; send me the lines above.")
        return 0 if same else 2
    finally:
        await engine.dispose()


def main() -> int:
    import local_db as db

    saved = db.local_settings()
    if "KT5_DB_OWNER_PASSWORD" not in saved:
        print("FAILED: this server has no local database ('Move database to this server' was not run).")
        return 1
    if "--run" in sys.argv:
        return asyncio.run(work())
    backups = sorted(db.BACKUPS.glob("kt5-*.dump"), key=lambda f: f.stat().st_mtime) if db.BACKUPS.is_dir() else []
    print("The latest saved copy of the database:",
          time.strftime("%d %b %Y %H:%M", time.localtime(backups[-1].stat().st_mtime)) if backups else "NONE")
    print("Stopping the KT5 programs...")
    for name, close in ((db.TASK, db.CLOSE_WEB), (db.SERVER_TASK, db.CLOSE_SERVER)):
        db.powershell("Stop-ScheduledTask -TaskName $env:T_NAME -ErrorAction SilentlyContinue; " + close, T_NAME=name)
    time.sleep(3)
    code = subprocess.call([str(db.VENV / "python.exe"), str(Path(__file__).resolve()), "--run"]
                           + (["--zero"] if ZERO else []),
                           cwd=db.ROOT / "backend", env=db.owner_env(saved))
    print("Starting the KT5 programs again...")
    db.restart_everything()
    return code


if __name__ == "__main__":
    sys.exit(main())
