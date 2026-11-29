"""Database setup on a hosted PostgreSQL such as Supabase: the schema owner is NOT a superuser,
and the host's public API roles (anon, authenticated, service_role) get grants on new tables."""

from __future__ import annotations

import os
import secrets
import subprocess
import sys
from pathlib import Path

import asyncpg
import pytest
from sqlalchemy.ext.asyncio import create_async_engine

from app.db.provision import API_ROLES, provision

DSN = os.environ.get("KT5_TEST_DATABASE_URL")
pytestmark = [pytest.mark.db, pytest.mark.skipif(not DSN, reason="KT5_TEST_DATABASE_URL not set")]
BACKEND = Path(__file__).resolve().parents[1]


@pytest.fixture
async def hosted():
    """A database whose owner has CREATEROLE and CREATEDB only, set up the way Supabase does it."""
    base = DSN.rsplit("/", 1)[0]
    host = base.split("@")[1]
    tag = secrets.token_hex(4)
    db, owner, app = f"kt5_hosted_{tag}", f"kt5_owner_{tag}", f"kt5_app_{tag}"
    admin = await asyncpg.connect(DSN)
    created = []
    for role in API_ROLES:
        if not await admin.fetchval("SELECT 1 FROM pg_roles WHERE rolname = $1", role):
            await admin.execute(f"CREATE ROLE {role} NOLOGIN")
            created.append(role)
    await admin.execute(f"CREATE ROLE {owner} LOGIN CREATEROLE CREATEDB PASSWORD 'owner-pw'")
    await admin.execute(f"CREATE DATABASE {db} OWNER {owner}")
    inside = await asyncpg.connect(f"{base}/{db}")
    await inside.execute(f"ALTER SCHEMA public OWNER TO {owner}")
    for kind in ("TABLES", "SEQUENCES"):
        await inside.execute(f"ALTER DEFAULT PRIVILEGES FOR ROLE {owner} IN SCHEMA public "
                             f"GRANT ALL ON {kind} TO {', '.join(API_ROLES)}")
    url = f"postgresql+asyncpg://{owner}:owner-pw@{host}/{db}"
    engine = create_async_engine(url)
    try:
        subprocess.run([sys.executable, "-m", "alembic", "upgrade", "head"], cwd=BACKEND, check=True,
                       capture_output=True, env={**os.environ, "KT5_DATABASE_URL": url})
        yield engine, inside, app, f"{host}/{db}"
    finally:
        await engine.dispose()
        await inside.close()
        await admin.execute(f"DROP DATABASE IF EXISTS {db} WITH (FORCE)")
        for role in (app, owner, *created):
            await admin.execute(f"DROP ROLE IF EXISTS {role}")
        await admin.close()


async def _exposed(conn) -> list:
    return await conn.fetch(
        "SELECT r.rolname, c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
        "CROSS JOIN pg_roles r WHERE n.nspname = 'public' AND r.rolname = ANY($1::text[]) AND "
        "((c.relkind IN ('r', 'v') AND has_table_privilege(r.oid, c.oid, 'SELECT, INSERT, UPDATE, DELETE')) OR "
        " (c.relkind = 'S' AND has_sequence_privilege(r.oid, c.oid, 'USAGE, SELECT, UPDATE')))", list(API_ROLES))


async def test_setup_works_without_superuser_and_closes_the_public_api_roles(hosted):
    engine, inside, app, where = hosted
    assert await _exposed(inside), "the fixture should start exposed, as Supabase would"
    password = secrets.token_hex(16)
    await provision(engine, password, role=app)
    await provision(engine, password, role=app)  # run after every migration
    assert await _exposed(inside) == []
    conn = await asyncpg.connect(f"postgresql://{app}:{password}@{where}")
    try:
        assert await conn.fetchval("SELECT count(*) FROM account_groups") == 2
        with pytest.raises(asyncpg.InsufficientPrivilegeError):
            await conn.execute("DELETE FROM journal_lines")
    finally:
        await conn.close()


async def test_tables_added_later_are_not_exposed_either(hosted):
    engine, inside, app, _ = hosted
    await provision(engine, secrets.token_hex(16), role=app)
    async with engine.begin() as c:
        await c.exec_driver_sql("CREATE TABLE added_later (id serial PRIMARY KEY)")
    assert await _exposed(inside) == []


async def test_a_role_with_dangerous_rights_is_refused(hosted):
    engine, inside, app, _ = hosted
    await inside.execute(f"CREATE ROLE {app} CREATEDB")
    with pytest.raises(RuntimeError, match="must not"):
        await provision(engine, secrets.token_hex(16), role=app)
