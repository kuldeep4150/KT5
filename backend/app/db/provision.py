"""Create the restricted database role the services run as:  python -m app.db.provision

Run after `alembic upgrade head`, connected as the schema OWNER (KT5_DATABASE_URL),
with KT5_APP_DB_PASSWORD set. Safe to repeat; run it after every migration.

The role can read and write rows but cannot alter the schema, disable the
append-only triggers or TRUNCATE, and cannot rewrite the ledger or deals even
if a trigger were missing. The owner needs CREATEROLE, not superuser.

Hosted databases such as Supabase also grant their public API roles access to new
tables; KT5 never uses that API, so every such grant is removed.
"""

from __future__ import annotations

import asyncio
import os
import re

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from app.core.config import get_settings
from app.db.tls import connect_args

APP_ROLE = "kt5_app"
API_ROLES = ("anon", "authenticated", "service_role")  # Supabase's REST/GraphQL API
# the tables with append-only triggers (migration 0001), plus the swap record that stops double charging
APPEND_ONLY = ("journal_entries", "journal_lines", "deals", "position_events", "risk_events", "audit_log",
               "swap_charges")


async def provision(engine: AsyncEngine, password: str, role: str = APP_ROLE) -> None:
    if not re.fullmatch(r"[a-z_][a-z0-9_]{0,62}", role):
        raise ValueError(f"invalid role name {role!r}")
    if len(password) < 16:
        raise ValueError("the application database password must be at least 16 characters")
    async with engine.begin() as c:
        attrs = (await c.execute(text(
            "SELECT rolsuper OR rolcreatedb OR rolcreaterole OR rolbypassrls OR rolreplication AS dangerous "
            "FROM pg_roles WHERE rolname = :r"), {"r": role})).first()
        if attrs is None:
            await c.exec_driver_sql(f'CREATE ROLE "{role}"')  # no special rights by default
        elif attrs.dangerous:
            # changing those attributes needs a superuser, which hosted owners are not
            raise RuntimeError(f"role {role!r} must not have superuser, createdb, createrole, bypassrls or "
                               "replication rights: remove them or drop the role")
        # ALTER ROLE takes no bind parameters: let the server quote the password
        stmt = await c.scalar(text("SELECT format('ALTER ROLE %I LOGIN PASSWORD %L', CAST(:r AS text), "
                                   "CAST(:p AS text))"), {"r": role, "p": password})
        await c.exec_driver_sql(stmt)
        for sql in (
            "REVOKE CREATE ON SCHEMA public FROM PUBLIC",
            f'GRANT USAGE ON SCHEMA public TO "{role}"',
            f'GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO "{role}"',
            f'GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO "{role}"',
            f'REVOKE INSERT, UPDATE, DELETE ON alembic_version FROM "{role}"',
        ):
            await c.exec_driver_sql(sql)
        existing = set((await c.scalars(text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'"))).all())
        for table in APPEND_ONLY:
            if table not in existing:
                raise RuntimeError(f"table {table!r} is missing: run the migrations first")
            await c.exec_driver_sql(f'REVOKE UPDATE, DELETE ON "{table}" FROM "{role}"')
        present = (await c.scalars(text("SELECT rolname FROM pg_roles WHERE rolname = ANY(:r)"),
                                   {"r": list(API_ROLES)})).all()
        for api_role in present:
            for kind in ("TABLES", "SEQUENCES"):
                await c.exec_driver_sql(f'REVOKE ALL ON ALL {kind} IN SCHEMA public FROM "{api_role}"')
                # and for whatever a later migration creates
                await c.exec_driver_sql(f'ALTER DEFAULT PRIVILEGES IN SCHEMA public REVOKE ALL ON {kind} '
                                        f'FROM "{api_role}"')


async def main() -> None:
    password = os.environ.get("KT5_APP_DB_PASSWORD", "")
    settings = get_settings()
    engine = create_async_engine(str(settings.database_url), connect_args=connect_args(settings))
    try:
        await provision(engine, password)
    finally:
        await engine.dispose()
    print(f"database role {APP_ROLE} is ready")


if __name__ == "__main__":
    asyncio.run(main())
