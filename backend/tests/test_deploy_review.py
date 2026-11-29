"""Regression tests from the Phase J review: clean shutdown, and the backup/restore scripts."""

from __future__ import annotations

import asyncio
import os
import secrets
import shutil
import signal
import subprocess
import sys
from asyncio.base_events import Server
from pathlib import Path

import asyncpg
import pytest
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.lifecycle import run_service
from app.db.provision import provision
from app.gateway.registry import InstrumentRegistry
from app.gateway.service import GatewayConfig, GatewayService
from app.gateway.stale import StaleMonitor
from tests.gateway_fakes import FakeClock, MemoryHealth, MemorySink, MemoryTicks, instrument
from tests.test_gateway_service import Bridge

DSN = os.environ.get("KT5_TEST_DATABASE_URL")
BACKEND = Path(__file__).resolve().parents[1]
ROOT = BACKEND.parent


# ------------------------------------------------------------------ shutdown
@pytest.mark.parametrize("greeted", [True, False], ids=["bridge-connected", "before-hello"])
async def test_gateway_stops_promptly_while_a_connection_is_open(monkeypatch, greeted):
    """The image runs Python 3.12, whose server does not close client connections by itself
    (3.13 added that): waiting for them hangs until Docker kills the process."""
    monkeypatch.setattr(Server, "close_clients", lambda self: None, raising=False)
    clock, sink, health = FakeClock(), MemorySink(), MemoryHealth()
    registry = InstrumentRegistry([instrument(1, "EURUSD", 5)])
    svc = GatewayService(GatewayConfig(heartbeat_timeout_ms=60_000, auth_timeout_ms=60_000), registry, sink,
                         MemoryTicks(), health, StaleMonitor(registry, sink, health, clock), clock_ms=clock)
    server = await svc.start("127.0.0.1", 0)
    serving = asyncio.create_task(svc.serve(server))
    b = Bridge(*await asyncio.open_connection("127.0.0.1", server.sockets[0].getsockname()[1]))
    if greeted:
        assert (await b.hello())["type"] == "welcome"
    else:
        await asyncio.sleep(0.1)
    serving.cancel()
    done, _ = await asyncio.wait([serving], timeout=3)
    assert done, "gateway did not stop"
    assert await b.closed()
    assert svc.active_sources == []
    if greeted:  # the disconnect is recorded before shutdown returns, so it can be flushed
        assert len(health.disconnects) == 1
    b.w.close()


def test_sigterm_cancels_the_service_so_its_cleanup_runs():
    """As PID 1 in a container, a process without a SIGTERM handler ignores `docker stop`."""
    before = signal.getsignal(signal.SIGTERM)
    cleaned = []

    async def main() -> int:
        asyncio.get_running_loop().call_later(0.1, signal.raise_signal, signal.SIGTERM)
        asyncio.get_running_loop().call_later(0.15, signal.raise_signal, signal.SIGTERM)  # twice is harmless
        try:
            await asyncio.sleep(30)
        finally:
            await asyncio.sleep(0.1)  # cleanup that awaits must be allowed to finish
            cleaned.append(True)
        return 5

    assert run_service(main) == 0 and cleaned == [True]
    assert signal.getsignal(signal.SIGTERM) == before


def test_run_service_passes_results_and_failures_through():
    async def ok() -> int:
        return 2

    async def broken() -> None:
        raise RuntimeError("boom")

    assert run_service(ok) == 2
    with pytest.raises(RuntimeError, match="boom"):  # a crash must exit non-zero so Docker restarts it
        run_service(broken)


@pytest.mark.parametrize("module", ["gateway/__main__.py", "engine/worker.py", "risk/worker.py", "maintenance.py"])
def test_every_long_running_process_handles_sigterm(module):
    assert "run_service(" in (BACKEND / "app" / module).read_text(encoding="utf-8")


# ------------------------------------------------------------------ backup and restore scripts
PG_BIN = os.environ.get("KT5_PG_BIN")
SH = shutil.which("sh")
needs_scripts = pytest.mark.skipif(
    not (DSN and SH and shutil.which("pg_restore", path=PG_BIN)),
    reason="needs KT5_TEST_DATABASE_URL, sh and the PostgreSQL client tools (KT5_PG_BIN)")

# stands in for `docker compose ... exec -T postgres <tool> <args>`: runs the tool against the test server
_DOCKER = """#!/bin/sh
while [ $# -gt 0 ] && [ "$1" != "postgres" ]; do shift; done
shift
tool="$1"; shift
[ "$tool" = "${FAIL_TOOL:-}" ] && { echo partial-output; exit 1; }
exec "$PG_DIR/$tool" "$@"
"""


def _script_env(tmp_path: Path) -> dict[str, str]:
    shim = tmp_path / "bin"
    shim.mkdir()
    (shim / "docker").write_text(_DOCKER, newline="\n")
    (shim / "docker").chmod(0o755)
    auth, host = DSN.split("://", 1)[1].rsplit("/", 1)[0].split("@")
    user, password = auth.split(":")
    assert user == "kt5", "the scripts connect as the owner, kt5"
    name, port = host.split(":")
    return {**os.environ, "PATH": f"{shim}{os.pathsep}{os.environ['PATH']}", "PGHOST": name, "PGPORT": port,
            "PGPASSWORD": password, "PG_DIR": Path(shutil.which("pg_restore", path=PG_BIN)).parent.as_posix()}


def _sh(env: dict[str, str], *args: str) -> subprocess.CompletedProcess:
    return subprocess.run([SH, *args], cwd=ROOT, env=env, capture_output=True, text=True, timeout=120)


@needs_scripts
async def test_restore_works_on_a_new_server_that_lacks_the_service_role(tmp_path: Path):
    """After losing the host, the restricted role doesn't exist yet: `provision` creates it
    afterwards. The restore must not depend on it."""
    base = DSN.rsplit("/", 1)[0]
    tag = secrets.token_hex(4)
    source, copy, role = f"kt5_src_{tag}", f"kt5_new_{tag}", f"kt5_gone_{tag}"
    archive = tmp_path / "old-host.dump"
    env = _script_env(tmp_path)
    admin = await asyncpg.connect(DSN)
    try:
        await admin.execute(f'CREATE DATABASE "{source}"')
        url = f"{base}/{source}".replace("postgresql://", "postgresql+asyncpg://")
        await asyncio.to_thread(subprocess.run, [sys.executable, "-m", "alembic", "upgrade", "head"], cwd=BACKEND,
                                env={**os.environ, "KT5_DATABASE_URL": url}, check=True, capture_output=True)
        engine = create_async_engine(url)
        try:
            await provision(engine, secrets.token_hex(16), role=role)
        finally:
            await engine.dispose()
        await asyncio.to_thread(subprocess.run, [shutil.which("pg_dump", path=PG_BIN), "--format=custom",
                                                 f"--file={archive}", f"{base}/{source}"], check=True)
        await admin.execute(f'DROP DATABASE "{source}" WITH (FORCE)')
        await admin.execute(f'DROP ROLE "{role}"')

        r = await asyncio.to_thread(_sh, env, "infra/scripts/restore.sh", archive.as_posix(), copy)
        assert r.returncode == 0, r.stderr
        assert "accounts disagreeing with the ledger: 0" in r.stdout
        again = await asyncio.to_thread(_sh, env, "infra/scripts/restore.sh", archive.as_posix(), copy)
        assert again.returncode != 0 and "already exists" in again.stderr  # never overwrites
    finally:
        for db in (source, copy):
            await admin.execute(f'DROP DATABASE IF EXISTS "{db}" WITH (FORCE)')
        await admin.execute(f'DROP ROLE IF EXISTS "{role}"')
        await admin.close()


@needs_scripts
def test_backup_writes_a_readable_dump_and_nothing_when_it_fails(tmp_path: Path):
    env = _script_env(tmp_path)
    out = tmp_path / "backups"
    r = _sh(env, "infra/scripts/backup.sh", out.as_posix())
    assert r.returncode == 0, r.stderr
    files = list(out.iterdir())
    assert len(files) == 1 and files[0].suffix == ".dump" and files[0].stat().st_size > 1000
    bad = tmp_path / "failed"
    assert _sh({**env, "FAIL_TOOL": "pg_dump"}, "infra/scripts/backup.sh", bad.as_posix()).returncode != 0
    assert list(bad.iterdir()) == []


# ------------------------------------------------------------------ runbooks
def test_runbooks_stop_services_before_migrating_and_show_finished_jobs():
    text = (ROOT / "docs" / "deployment.md").read_text(encoding="utf-8")
    upgrade = text.split("## Upgrading")[1].split("\n## ")[0]
    assert upgrade.index("kt5 stop") < upgrade.index("up -d")
    assert "ps -a" in text  # plain `ps` hides the exited migrate and provision jobs
