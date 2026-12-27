"""Sets commission to zero everywhere: every account group, every symbol's own setting and every client's own setting.

    py scripts/zero_commission.py        (use 'Zero commission.cmd')

Afterwards the admin sets the real commission from the back office (Settings > account group, or a market's
'Commission and swap...'). Nothing else is touched. Needs no restart.
"""
from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))


async def work() -> int:
    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import create_async_engine

    engine = create_async_engine(os.environ["KT5_DATABASE_URL"])
    try:
        async with engine.connect() as c:
            g = await c.scalar(text("SELECT count(*) FROM account_groups WHERE commission_per_lot <> 0"))
            s = await c.scalar(text("SELECT count(*) FROM group_symbols WHERE commission_per_lot IS NOT NULL"))
            a = await c.scalar(text("SELECT count(*) FROM trading_accounts WHERE commission_per_lot IS NOT NULL"))
        print(f"Account groups with a commission: {g}\nSymbol settings with their own commission: {s}\n"
              f"Client accounts with their own commission: {a}")
        if input("Type YES to set all of them to zero: ").strip() != "YES":
            print("Cancelled. Nothing was changed.")
            return 1
        async with engine.begin() as c:
            await c.exec_driver_sql("UPDATE account_groups SET commission_per_lot = 0")
            await c.exec_driver_sql("UPDATE group_symbols SET commission_per_lot = NULL")
            await c.exec_driver_sql("UPDATE trading_accounts SET commission_per_lot = NULL")
        print("\nSUCCESS: commission is zero everywhere. Set the real one in the back office when ready.")
        return 0
    finally:
        await engine.dispose()


def main() -> int:
    import local_db as db

    saved = db.local_settings()
    if "KT5_DB_OWNER_PASSWORD" not in saved:
        print("FAILED: this server has no local database ('Move database to this server' was not run).")
        return 1
    os.environ.update(db.owner_env(saved))
    return asyncio.run(work())


if __name__ == "__main__":
    sys.exit(main())
