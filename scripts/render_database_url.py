"""Builds the address the Render services use (the restricted role) from infra/owner.env.

    python scripts/render_database_url.py          copy it to the clipboard (never printed)
    python scripts/render_database_url.py --test   check that the restricted role can sign in
"""

from __future__ import annotations

import asyncio
import re
import subprocess
import sys

from setup_database import ROOT, URL_LINE


def build() -> str:
    text = (ROOT / "infra" / "owner.env").read_text(encoding="utf-8-sig")
    url = URL_LINE.search(text)
    password = re.search(r"^KT5_APP_DB_PASSWORD=([A-Za-z0-9]{16,})\s*$", text, re.M)
    if not url or not password or "." not in url[2]:
        raise SystemExit("infra/owner.env is incomplete: run 'Setup database' first.")
    project = url[2].split(".", 1)[1]
    return f"{url[1]}kt5_app.{project}:{password[1]}@{url[4].strip()}"


async def test(url: str) -> None:
    import asyncpg

    dsn = url.replace("+asyncpg", "").replace("?ssl=require", "")
    try:
        connection = await asyncpg.connect(dsn, ssl="require", timeout=30)
    except Exception as error:  # report the kind of failure, never the address
        raise SystemExit(f"FAILED: {type(error).__name__}: {str(error)[:200]}") from None
    try:
        row = await connection.fetchrow("SELECT current_user AS who, version_num FROM alembic_version")
        print(f"SUCCESS: signed in as {row['who']}, database version {row['version_num']}")
    finally:
        await connection.close()


if __name__ == "__main__":
    if "--test" in sys.argv:
        asyncio.run(test(build()))
    else:
        subprocess.run("clip", input=build(), text=True, check=True)
        print("Copied. In Render, press Ctrl+V in the KT5_DATABASE_URL box.")
