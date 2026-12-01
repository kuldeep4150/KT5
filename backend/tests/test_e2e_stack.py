"""End to end: the real processes, wired as in production, against real PostgreSQL.

Creates a throw-away database, migrates it as the owner, provisions a restricted
role, then starts API, gateway (TLS when `openssl` is available), trigger,
risk and maintenance processes with KT5_ENV=prod and drives them over the network
only, ending with a backup and restore.

Redis: KT5_E2E_REDIS_URL if set, otherwise an in-process fakeredis TCP server.
Needs KT5_TEST_DATABASE_URL pointing at a server where that user may create
databases and roles.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import re
import secrets
import shutil
import socket
import ssl
import struct
import subprocess
import sys
import threading
import time
from decimal import Decimal
from pathlib import Path

import asyncpg
import httpx
import orjson
import pytest
from sqlalchemy.ext.asyncio import create_async_engine

from app.core import heartbeat
from app.db.provision import provision

DSN = os.environ.get("KT5_TEST_DATABASE_URL")
pytestmark = [pytest.mark.e2e, pytest.mark.skipif(not DSN, reason="KT5_TEST_DATABASE_URL not set")]
BACKEND = Path(__file__).resolve().parents[1]
D = Decimal
ROLE = "kt5_e2e_app"


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


async def _until(what: str, check, timeout_s: float = 20, every_s: float = 0.2):
    deadline = time.monotonic() + timeout_s
    last = None
    while time.monotonic() < deadline:
        try:
            last = await check()
            if last:
                return last
        except (httpx.TransportError, OSError) as exc:
            last = exc
        await asyncio.sleep(every_s)
    raise AssertionError(f"timed out waiting for {what}; last: {last!r}")


class Stack:
    def __init__(self, folder: Path, env: dict[str, str]) -> None:
        self.folder, self.env, self.procs = folder, env, {}

    def start(self, name: str, *args: str) -> None:
        log = (self.folder / f"{name}.log").open("wb")
        self.procs[name] = (subprocess.Popen([sys.executable, "-m", *args], cwd=BACKEND, env=self.env,
                                             stdout=log, stderr=subprocess.STDOUT), log)

    async def run(self, *args: str, env: dict[str, str] | None = None) -> str:
        """A one-shot command, off the event loop (the bridge must keep sending)."""
        p = await asyncio.to_thread(subprocess.run, [sys.executable, "-m", *args], cwd=BACKEND,
                                    env=env or self.env, capture_output=True, text=True, timeout=60)
        assert p.returncode == 0, f"{args} exited {p.returncode}\n{p.stdout}\n{p.stderr}"
        return p.stdout

    def tail(self) -> str:
        return "\n".join(f"----- {n}\n" + (self.folder / f"{n}.log").read_text(errors="replace")[-2500:]
                         for n in self.procs)

    def stop(self) -> None:
        for proc, log in self.procs.values():
            proc.terminate()
            try:
                proc.wait(10)
            except subprocess.TimeoutExpired:
                proc.kill()
            log.close()


class Bridge:
    """A scripted price bridge: sends the current EURUSD price, moving in small steps
    (a jump would be held back by the gateway's spike filter)."""

    def __init__(self, port: int, key: str, tls: ssl.SSLContext | None) -> None:
        self.port, self.key, self.tls = port, key, tls
        self.bid = self.target = D("1.08500")
        self.step = D("0.00005")
        self._task: asyncio.Task | None = None

    @staticmethod
    def _frame(obj: dict) -> bytes:
        payload = orjson.dumps(obj)
        return struct.pack(">I", len(payload)) + payload

    async def start(self) -> None:
        reader, writer = await asyncio.open_connection("127.0.0.1", self.port, ssl=self.tls,
                                                       server_hostname="localhost" if self.tls else None)
        session = int(time.time() * 1000)
        writer.write(self._frame({"type": "hello", "v": 1, "source": "e2e", "key": self.key, "session": session,
                                  "tz_offset_s": 0, "symbols": ["EURUSD"],
                                  "terminal": {"company": "e2e", "server": "e2e", "build": 0, "connected": True}}))
        await writer.drain()
        (n,) = struct.unpack(">I", await reader.readexactly(4))
        reply = orjson.loads(await reader.readexactly(n))
        assert reply["type"] == "welcome", reply
        self._task = asyncio.create_task(self._send(writer, session * 1_000_000))

    async def _send(self, writer: asyncio.StreamWriter, seq: int) -> None:
        try:
            while True:
                if self.bid != self.target:
                    delta = max(-self.step, min(self.step, self.target - self.bid))
                    self.bid += delta
                now = int(time.time() * 1000)
                seq += 2
                writer.write(self._frame({"type": "ticks", "q": [
                    [seq, "EURUSD", str(self.bid), str(self.bid + D("0.00008")), "", "", now, 0]]}))
                writer.write(self._frame({"type": "hb", "seq": seq + 1, "t": now, "connected": True, "tz": 0}))
                await writer.drain()
                await asyncio.sleep(0.1)
        finally:
            writer.close()

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError, ConnectionError):
                await self._task
            self._task = None


def _self_signed(folder: Path) -> tuple[str, str] | None:
    openssl = shutil.which("openssl")
    if openssl is None:
        return None
    crt, key = folder / "gateway.crt", folder / "gateway.key"
    subprocess.run([openssl, "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2", "-subj",
                    "/CN=localhost", "-addext", "subjectAltName=DNS:localhost", "-keyout", str(key),
                    "-out", str(crt)], check=True, capture_output=True,
                   env={**os.environ, "MSYS_NO_PATHCONV": "1"})
    return str(crt), str(key)


def _nonblocking(base: type) -> type:
    """fakeredis makes its sockets non-blocking with fcntl, which Windows lacks: there a
    blocked read would keep published messages from ever reaching a subscriber."""

    class Handler(base):  # type: ignore[misc, valid-type]
        def setup(self) -> None:
            super().setup()
            self.connection.setblocking(False)
            readline = self.rfile.readline
            self.rfile.readline = lambda *a: readline(*a) or b""

    return Handler


@contextlib.contextmanager
def _redis_url():
    if url := os.environ.get("KT5_E2E_REDIS_URL"):
        yield url
        return
    from fakeredis import TcpFakeServer

    port = _free_port()
    server = TcpFakeServer(("127.0.0.1", port), server_type="redis")
    server.daemon_threads = True
    if sys.platform == "win32":
        server.RequestHandlerClass = _nonblocking(server.RequestHandlerClass)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"redis://127.0.0.1:{port}/0"
    finally:
        server.shutdown()
        server.server_close()


async def _restore_check(base: str, source: str, copy: str, folder: Path) -> bool:
    """The runbook's backup and restore. False if the PostgreSQL client tools aren't found."""
    bin_dir = os.environ.get("KT5_PG_BIN")
    dump = shutil.which("pg_dump", path=bin_dir)
    restore = shutil.which("pg_restore", path=bin_dir)
    if not dump or not restore:
        return False
    archive = folder / "kt5.dump"
    for cmd in ([dump, "--format=custom", f"--file={archive}", f"{base}/{source}"],
                [restore, "--exit-on-error", f"--dbname={base}/{copy}", str(archive)]):
        p = await asyncio.to_thread(subprocess.run, cmd, capture_output=True, text=True, timeout=120)
        assert p.returncode == 0, p.stderr
    a, b = await asyncpg.connect(f"{base}/{source}"), await asyncpg.connect(f"{base}/{copy}")
    try:
        for table in ("users", "trading_accounts", "journal_entries", "journal_lines", "deals", "positions"):
            q = f"SELECT count(*) FROM {table}"
            assert await a.fetchval(q) == await b.fetchval(q), table
        balances = "SELECT login, balance, credit FROM trading_accounts ORDER BY login"
        assert await a.fetch(balances) == await b.fetch(balances)
        assert await b.fetchval("SELECT count(*) FROM v_account_balance_drift") == 0
        with pytest.raises(asyncpg.RestrictViolationError, match="append-only"):  # protections came back with the data
            await b.execute("UPDATE journal_lines SET debit = debit")
    finally:
        await a.close()
        await b.close()
    return True


async def test_production_topology(tmp_path: Path) -> None:
    base = DSN.rsplit("/", 1)[0]
    name = f"kt5_e2e_{secrets.token_hex(4)}"
    copy = f"{name}_restore"
    app_pw = secrets.token_hex(16)
    admin_conn = await asyncpg.connect(DSN)
    await admin_conn.execute(f'CREATE DATABASE "{name}"')
    await admin_conn.execute(f'CREATE DATABASE "{copy}"')
    stack: Stack | None = None
    try:
        with _redis_url() as redis_url:
            api_port, gw_port = _free_port(), _free_port()
            cert = _self_signed(tmp_path)
            host = base.split("@")[1]
            env = {k: v for k, v in os.environ.items() if not k.startswith("KT5_")}
            env |= {
                "KT5_ENV": "prod", "KT5_REDIS_URL": redis_url, "KT5_JWT_SECRET": secrets.token_hex(32),
                "KT5_ALLOWED_ORIGINS": '["https://kt5.test"]', "KT5_GATEWAY_PORT": str(gw_port),
                "KT5_HEARTBEAT_DIR": str(tmp_path / "hb"), "KT5_DB_POOL_SIZE": "5",
                "KT5_DATABASE_URL": f"postgresql+asyncpg://{ROLE}:{app_pw}@{host}/{name}",
            }
            if cert:
                env |= {"KT5_GATEWAY_TLS_CERT": cert[0], "KT5_GATEWAY_TLS_KEY": cert[1]}
            else:
                env["KT5_GATEWAY_ALLOW_PLAINTEXT"] = "true"
            stack = Stack(tmp_path, env)
            owner_url = f"{base}/{name}".replace("postgresql://", "postgresql+asyncpg://")
            await stack.run("alembic", "upgrade", "head", env={**env, "KT5_DATABASE_URL": owner_url})
            owner = create_async_engine(owner_url)
            try:
                await provision(owner, app_pw, role=ROLE)
                await provision(owner, app_pw, role=ROLE)  # repeating it is safe
            finally:
                await owner.dispose()
            try:
                await _scenario(stack, api_port, gw_port, cert, f"postgresql://{ROLE}:{app_pw}@{host}/{name}")
            except BaseException:
                print(stack.tail())
                raise
            finally:
                stack.stop()
            if not await _restore_check(base, name, copy, tmp_path):
                print("pg_dump/pg_restore not found: restore check skipped (set KT5_PG_BIN)")
    finally:
        for db in (name, copy):
            await admin_conn.execute(f'DROP DATABASE IF EXISTS "{db}" WITH (FORCE)')
        await admin_conn.execute(f'DROP ROLE IF EXISTS "{ROLE}"')
        await admin_conn.close()


async def _scenario(stack: Stack, api_port: int, gw_port: int, cert, app_dsn: str) -> None:
    key = re.search(r"api key: (\S+)", await stack.run("app.gateway.cli", "create-source", "e2e")).group(1)
    stack.start("api", "uvicorn", "app.main:app", "--port", str(api_port), "--proxy-headers",
                "--forwarded-allow-ips=*")  # one argument: on Windows a bare * is glob-expanded
    stack.start("gateway", "app.gateway")
    stack.start("trigger", "app.engine.worker")
    stack.start("risk", "app.risk.worker")
    stack.start("maintenance", "app.maintenance")
    tls = ssl.create_default_context(cafile=cert[0]) if cert else None

    async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{api_port}", timeout=15) as c:
        await _until("API ready", lambda: _status(c, "/health/ready", 200), 40)

        async def connect() -> Bridge:
            b = Bridge(gw_port, key, tls)

            async def go():
                await b.start()
                return b

            return await _until("gateway", go, 30)

        bridge = await connect()

        # ---- people and money -------------------------------------------------
        async def signup(email: str, pw: str) -> None:
            r = await c.post("/api/v1/auth/register", json={"email": email, "password": pw, "phone": "+919800000000", "full_name": "E2E"})
            assert r.status_code == 201, r.text

        async def signin(email: str, pw: str) -> dict:
            r = await c.post("/api/v1/auth/login", json={"email": email, "password": pw})
            assert r.status_code == 200, r.text
            return {"Authorization": f"Bearer {r.json()['access_token']}"}

        pw = secrets.token_urlsafe(18)
        await signup("client@example.com", pw)
        await signup("ops@example.com", pw)
        await stack.run("app.cli", "create-admin", "ops@example.com")  # promotes, so no password prompt
        client, admin = await signin("client@example.com", pw), await signin("ops@example.com", pw)
        r = await c.post("/api/v1/accounts", headers=client, json={"account_type": "STANDARD", "leverage": 100})
        assert r.status_code == 201, r.text
        login = r.json()["login"]
        acct = f"/api/v1/accounts/{login}"
        r = await c.post(f"/api/v1/admin/accounts/{login}/money", headers=admin, json={
            "operation": "deposit", "amount": "10000", "comment": "e2e funding", "request_id": "e2e-fund-1"})
        assert r.status_code == 200, r.text

        # ---- trading: market order, then TP and a pending order fired by the worker -----
        async def order(**body):
            return await c.post(f"{acct}/orders", headers=client, json={"symbol": "EURUSD", **body})

        async def buy():
            r = await order(type="BUY", volume="0.10", tp="1.08560", sl="1.08300", client_request_id="e2e-buy-1")
            return r if r.status_code == 201 else None

        first = (await _until("a live price", buy)).json()
        assert first["state"] == "FILLED" and D(first["price"]) == D("1.08508")
        r = await order(type="BUY_STOP", volume="0.01", price="1.08540")
        assert r.status_code == 201 and r.json()["state"] == "PLACED", r.text

        bridge.target = D("1.08600")

        async def positions() -> list[dict]:
            return (await c.get(f"{acct}/positions", headers=client)).json()

        async def triggered():
            held = await positions()
            return held if len(held) == 1 and held[0]["ticket"] != first["position_ticket"] else None

        held = await _until("take-profit and buy-stop", triggered)
        assert D(held[0]["volume"]) == D("0.01")
        deals = (await c.get(f"{acct}/deals", headers=client)).json()
        assert sorted(d["reason"] for d in deals) == ["CLIENT", "CLIENT", "TP"], deals

        # ---- a dead feed stops market orders ----------------------------------
        await bridge.stop()

        async def refused():
            r = await order(type="BUY", volume="0.01")
            # for an instant at the staleness boundary the price passes and the conversion rate fails first
            boundary = r.status_code == 409 and r.json()["error"] == "CONVERSION_UNAVAILABLE"
            return r if r.status_code == 409 and not boundary else None

        stale = await _until("stale price refusal", refused, 15, 0.5)
        assert stale.json()["error"] in ("PRICE_STALE", "STALE_PRICE", "PRICE_UNAVAILABLE"), stale.text

        # ---- stop-out by the risk worker --------------------------------------
        last = bridge.target
        bridge = await connect()
        bridge.bid = bridge.target = last

        async def big():
            r = await order(type="BUY", volume="8")
            return r if r.status_code == 201 else None

        large = (await _until("price back", big)).json()
        bridge.step, bridge.target = D("0.00030"), D("1.07700")

        async def stopped_out():
            deals = (await c.get(f"{acct}/deals", headers=client)).json()
            return [d for d in deals if d["reason"] == "STOP_OUT"]

        liquidated = await _until("stop-out", stopped_out, 40)
        assert large["position_ticket"] in {d["position_ticket"] for d in liquidated}, liquidated
        await bridge.stop()

        # ---- operations ---------------------------------------------------------
        overview = (await c.get("/api/v1/admin/overview", headers=admin)).json()
        assert overview["ledger_drift"] == 0
        await stack.run("app.maintenance", "--once")  # exit code 2 if the books are wrong
        os.environ[heartbeat.ENV] = stack.env[heartbeat.ENV]
        try:
            for service in ("gateway", "trigger", "risk", "maintenance"):
                assert heartbeat.main([service, "--max-age", "15"]) == 0, service
        finally:
            del os.environ[heartbeat.ENV]
        for name, (proc, _) in stack.procs.items():
            assert proc.poll() is None, f"{name} exited"
        for name in stack.procs:
            assert "Traceback" not in (stack.folder / f"{name}.log").read_text(errors="replace"), name

    await _role_is_restricted(app_dsn)


async def _status(c: httpx.AsyncClient, path: str, code: int) -> bool:
    return (await c.get(path)).status_code == code


async def _role_is_restricted(dsn: str) -> None:
    conn = await asyncpg.connect(dsn)
    try:
        for sql in (
            "UPDATE journal_lines SET debit = debit",
            "DELETE FROM deals",
            "DELETE FROM audit_log",
            "TRUNCATE ticks",
            "ALTER TABLE journal_lines DISABLE TRIGGER ALL",
            "DROP TABLE bars",
            "CREATE TABLE sneaky (id int)",
            "UPDATE alembic_version SET version_num = 'x'",
        ):
            with pytest.raises(asyncpg.InsufficientPrivilegeError):
                await conn.execute(sql)
    finally:
        await conn.close()
