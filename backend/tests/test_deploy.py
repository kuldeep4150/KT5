"""Phase J: housekeeping, health checks and the deployment files."""

from __future__ import annotations

import ast
import json
import os
import re
import sys
import tomllib
from datetime import UTC, datetime, timedelta
from pathlib import Path

import fakeredis
import httpx
import pytest
import yaml
from sqlalchemy import func, select, text

from app import maintenance
from app.core import heartbeat
from app.core.config import Settings
from app.db.provision import APPEND_ONLY, provision
from app.main import create_app
from app.models import BridgeSource, Tick
from app.models.enums import BridgeStatus
from tests.test_engine_db import env  # noqa: F401  (fixture)

DSN = os.environ.get("KT5_TEST_DATABASE_URL")
needs_db = pytest.mark.skipif(not DSN, reason="KT5_TEST_DATABASE_URL not set")
BACKEND = Path(__file__).resolve().parents[1]
ROOT = BACKEND.parent


# ------------------------------------------------------------------ heartbeat
def test_heartbeat_reports_missing_fresh_and_old(tmp_path, monkeypatch):
    monkeypatch.setenv(heartbeat.ENV, str(tmp_path / "hb"))
    assert heartbeat.main(["risk"]) == 1
    heartbeat.beat("risk")
    assert heartbeat.main(["risk", "--max-age", "5"]) == 0
    old = (datetime.now(UTC) - timedelta(seconds=60)).timestamp()
    os.utime(tmp_path / "hb" / "risk", (old, old))
    assert heartbeat.main(["risk", "--max-age", "5"]) == 1


def test_heartbeat_is_off_without_a_folder(monkeypatch):
    monkeypatch.delenv(heartbeat.ENV, raising=False)
    heartbeat.beat("risk")
    assert heartbeat.age_s("risk") is None and heartbeat.main(["risk"]) == 1


def test_heartbeat_never_raises_when_the_folder_cannot_be_written(tmp_path, monkeypatch):
    blocker = tmp_path / "file"
    blocker.write_text("x")
    monkeypatch.setenv(heartbeat.ENV, str(blocker))
    heartbeat.beat("trigger")


# ------------------------------------------------------------------ readiness
async def _get(app, path):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        return await c.get(path)


async def test_not_ready_without_database_or_redis_but_alive():
    app = create_app()
    r = await _get(app, "/health/ready")
    assert r.status_code == 503 and r.json() == {"status": "unavailable", "database": False, "redis": False}
    assert (await _get(app, "/health")).status_code == 200


@needs_db
async def test_ready_needs_both_database_and_redis(env):  # noqa: F811
    app = create_app(sessionmaker=env.sm, redis=fakeredis.FakeAsyncRedis())
    assert (await _get(app, "/health/ready")).status_code == 200
    server = fakeredis.FakeServer()
    server.connected = False
    app = create_app(sessionmaker=env.sm, redis=fakeredis.FakeAsyncRedis(server=server))
    r = await _get(app, "/health/ready")
    assert r.status_code == 503 and r.json()["database"] is True and r.json()["redis"] is False


# ------------------------------------------------------------------ maintenance
@needs_db
async def test_old_ticks_are_deleted_in_batches_and_recent_ones_kept(env):  # noqa: F811
    now = datetime.now(UTC)
    async with env.sm() as s, s.begin():
        await s.execute(text("DELETE FROM ticks"))
        src = BridgeSource(name=f"maint-{now.timestamp()}", api_key_hash="x" * 64, status=BridgeStatus.DISCONNECTED)
        s.add(src)
        await s.flush()
        iid = await s.scalar(text("SELECT id FROM instruments WHERE symbol = 'EURUSD'"))
        for i, age_days in enumerate([40] * 7 + [1] * 3):
            at = now - timedelta(days=age_days)
            s.add(Tick(instrument_id=iid, source_id=src.id, sequence=i, bid=1, ask=1, source_ts=at, received_at=at))
            await s.flush()  # ids in age order, as the gateway writes them

    async def count() -> int:
        async with env.sm() as s:
            return await s.scalar(select(func.count()).select_from(Tick))

    assert await maintenance.purge_ticks(env.sm, 0, batch=3) == 0 and await count() == 10  # 0 = keep forever
    assert await maintenance.purge_ticks(env.sm, 30, batch=3) == 7
    assert await count() == 3
    assert await maintenance.purge_ticks(env.sm, 30, batch=3) == 0


@needs_db
async def test_maintenance_pass_reports_healthy_books(env):  # noqa: F811
    await env.account(deposit="100")
    report = await maintenance.run_once(env.sm, retention_days=0)
    assert report.books_ok and report.ticks_deleted == 0


@needs_db
async def test_maintenance_notices_a_balance_that_disagrees_with_the_ledger(env, caplog):  # noqa: F811
    """Only possible by getting round the triggers (a superuser, a bad restore): break it that way."""
    login = await env.account(deposit="100")

    async def shift(amount: int) -> None:
        async with env.sm() as s, s.begin():
            await s.execute(text("SET LOCAL session_replication_role = replica"))  # triggers off, this tx only
            await s.execute(text("UPDATE trading_accounts SET balance = balance + :a WHERE login = :l"),
                            {"a": amount, "l": login})

    await shift(5)
    try:
        report = await maintenance.run_once(env.sm, retention_days=0)
        assert report.drifted_accounts == 1 and not report.books_ok
        assert any(r.levelname == "CRITICAL" for r in caplog.records)
    finally:
        await shift(-5)
    assert (await maintenance.check_books(env.sm)) == (0, 0)


# ------------------------------------------------------------------ database role
@pytest.mark.parametrize(("password", "role"), [("short", "kt5_app"), ("x" * 20, 'bad"name')])
async def test_provision_rejects_weak_passwords_and_unsafe_role_names(password, role):
    with pytest.raises(ValueError):
        await provision(None, password, role=role)  # refused before touching the database


def test_every_table_with_an_append_only_trigger_is_protected_by_grants():
    source = (BACKEND / "alembic" / "versions" / "0001_initial_schema.py").read_text(encoding="utf-8")
    block = re.search(r"APPEND_ONLY_TABLES = \((.*?)\)", source, re.S).group(1)
    assert set(re.findall(r'"(\w+)"', block)) <= set(APPEND_ONLY)


# ------------------------------------------------------------------ packaging and deployment files
def test_every_imported_package_is_declared():
    """The image installs only what pyproject lists; a missing entry shows up as a crash at start."""
    project = tomllib.loads((BACKEND / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    declared = {re.split(r"[\[<>=;]", d)[0].lower().replace("-", "_") for d in project["dependencies"]}
    provided_by = {"argon2": "argon2_cffi", "jwt": "pyjwt"}
    imported = set()
    for path in (BACKEND / "app").rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                imported |= {a.name.split(".")[0] for a in node.names}
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                imported.add(node.module.split(".")[0])
    imported -= set(sys.stdlib_module_names) | {"app"}
    assert {provided_by.get(m, m) for m in imported} <= declared
    if "EmailStr" in (BACKEND / "app" / "schemas.py").read_text(encoding="utf-8"):
        assert any(d.startswith("pydantic[email]") for d in project["dependencies"])
    locked = {line.split("==")[0].lower().replace("-", "_")
              for line in (BACKEND / "requirements.lock").read_text().splitlines() if "==" in line}
    assert declared | {"email_validator"} <= locked


def _compose() -> dict:
    return yaml.safe_load((ROOT / "infra" / "docker-compose.yml").read_text(encoding="utf-8"))


def test_compose_publishes_only_the_web_server_and_the_gateway():
    services = _compose()["services"]
    assert {n for n, s in services.items() if s.get("ports")} == {"web", "gateway"}


def test_compose_services_use_the_restricted_role_and_only_setup_jobs_own_the_schema():
    services = _compose()["services"]
    for name in ("api", "gateway", "trigger", "risk", "maintenance"):
        environment = services[name]["environment"]
        assert environment["KT5_DATABASE_URL"].startswith("postgresql+asyncpg://kt5_app:"), name
        assert "KT5_DB_OWNER_PASSWORD" not in str(environment), name
        assert environment["KT5_ENV"] == "prod" and services[name]["read_only"] is True, name
    for name in ("migrate", "provision"):
        assert services[name]["environment"]["KT5_DATABASE_URL"].startswith("postgresql+asyncpg://kt5:"), name


def test_every_compose_variable_is_in_the_example_env_file():
    used = set(re.findall(r"\$\{(KT5_\w+)", (ROOT / "infra" / "docker-compose.yml").read_text(encoding="utf-8")))
    example = (ROOT / "infra" / ".env.prod.example").read_text(encoding="utf-8")
    assert used <= set(re.findall(r"^(?:# )?(KT5_\w+)=", example, re.M))


def test_compose_health_checks_name_real_heartbeats():
    services = _compose()["services"]
    sources = "".join(p.read_text(encoding="utf-8") for p in (BACKEND / "app").rglob("*.py"))
    for name in ("gateway", "trigger", "risk", "maintenance"):
        assert name in services[name]["healthcheck"]["test"] and f'beat("{name}")' in sources, name


def test_nginx_overwrites_the_client_address_and_keeps_security_headers_everywhere():
    nginx = ROOT / "infra" / "nginx"
    proxy = (nginx / "proxy.conf").read_text(encoding="utf-8")
    assert "X-Forwarded-For $remote_addr;" in proxy and "proxy_add_x_forwarded_for" not in proxy
    conf = (nginx / "kt5.conf").read_text(encoding="utf-8")
    assert conf.count("{") == conf.count("}")
    for block in re.findall(r"location [^{]*\{([^}]*)\}", conf):
        if "add_header" in block:  # add_header in a location drops the inherited ones
            assert "security-headers.conf" in block
        if "proxy_pass" in block:
            assert "proxy.conf" in block


# ------------------------------------------------------------------ hosted setup (Render + Supabase)
def _blueprint() -> dict:
    return yaml.safe_load((ROOT / "render.yaml").read_text(encoding="utf-8"))


def test_blueprint_keeps_one_of_each_worker_in_one_region_without_stored_secrets():
    plan = _blueprint()
    services = {s["name"]: s for s in plan["services"]}
    assert {s["region"] for s in services.values()} == {services["kt5-web"]["region"]}
    commands = {s["dockerCommand"].split()[-1] for s in services.values() if s["type"] == "worker"}
    assert commands == {"app.engine.worker", "app.risk.worker", "app.maintenance"}
    for s in services.values():
        if s["type"] == "keyvalue":
            assert s["maxmemoryPolicy"] == "noeviction" and not any(
                e["source"].startswith("0.0.0.0") for e in s["ipAllowList"])
            continue
        variables = {e["key"]: e for e in s["envVars"] if "key" in e}
        assert s["numInstances"] == 1 and s["autoDeployTrigger"] == "off"
        assert variables["KT5_DATABASE_URL"] == {"key": "KT5_DATABASE_URL", "sync": False}  # typed into the dashboard
    text = (ROOT / "render.yaml").read_text(encoding="utf-8")
    assert "KT5_APP_DB_PASSWORD" not in text and "postgres." not in text  # no owner access on Render


def test_render_settings_pass_the_production_startup_check():
    shared = {e["key"]: e.get("value", "x" * 48) for e in _blueprint()["envVarGroups"][0]["envVars"]}
    values = {k.removeprefix("KT5_").lower(): v for k, v in shared.items()}
    values["allowed_origins"] = json.loads(values["allowed_origins"])
    assert Settings(**values).env == "prod"


def test_free_blueprint_uses_only_free_services_and_stores_no_secrets():
    text = (ROOT / "render-free.yaml").read_text(encoding="utf-8")
    plan = yaml.safe_load(text)
    services = {s["name"]: s for s in plan["services"]}
    assert {s["type"] for s in services.values()} == {"web", "keyvalue"}  # no free workers exist
    assert {s["plan"] for s in services.values()} == {"free"}
    assert {s["region"] for s in services.values()} == {"singapore"}
    allowed = [e["source"] for e in services["kt5-redis"]["ipAllowList"]]
    assert all(source.endswith("/32") and not source.startswith("0.") for source in allowed)  # single hosts only
    variables = {e["key"]: e for e in services["kt5-web"]["envVars"] if "key" in e}
    assert variables["KT5_DATABASE_URL"] == {"key": "KT5_DATABASE_URL", "sync": False}
    assert plan["envVarGroups"] == _blueprint()["envVarGroups"]  # same settings as the paid plan
    assert "KT5_APP_DB_PASSWORD" not in text and "postgres." not in text


def test_local_runner_starts_every_program_the_free_plan_leaves_out():
    runner = (ROOT / "scripts" / "run_local_services.py").read_text(encoding="utf-8")
    workers = [s["dockerCommand"].split()[-1] for s in _blueprint()["services"] if s["type"] == "worker"]
    for module in ["app.gateway", *workers]:
        assert f'"{module}"' in runner, module


@pytest.mark.parametrize("name", ["gateway.env.example", "owner.env.example"])
def test_example_settings_files_name_only_real_settings(name):
    text = (ROOT / "infra" / name).read_text(encoding="utf-8")
    for key in re.findall(r"^(?:# )?(KT5_\w+)=", text, re.M):
        assert key == "KT5_APP_DB_PASSWORD" or key.removeprefix("KT5_").lower() in Settings.model_fields, key


def test_secrets_are_ignored_by_git():
    ignored = (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
    for pattern in ("backend/scripts/dev_seed.json", "infra/*.env", ".env", "*.key", "*.pem", "*.dump",
                    "!.env.*.example"):  # ...while the example files are committed
        assert pattern in ignored, pattern


def test_render_image_contains_the_terminal_and_the_migrations():
    dockerfile = (ROOT / "Dockerfile.render").read_text(encoding="utf-8")
    assert "KT5_WEB_DIR=/srv/kt5/web" in dockerfile and "COPY --from=web /src/dist ./web" in dockerfile
    assert "COPY backend/alembic ./alembic" in dockerfile and "--no-proxy-headers" in dockerfile
    allowed = (ROOT / ".dockerignore").read_text(encoding="utf-8").splitlines()
    assert "!backend/" in allowed and "!frontend/" in allowed and "backend/scripts/" in allowed

