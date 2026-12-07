"""Runs the KT5 database on this Windows server (PostgreSQL), instead of Supabase.

    py scripts/local_db.py                 install PostgreSQL, create an EMPTY KT5 database, switch KT5 to it
    py scripts/local_db.py migrate         after a code update: bring the database up to date
    py scripts/local_db.py admin           create (or promote) the first back-office administrator
    py scripts/local_db.py symbols         add the extra symbols (crypto, silver, forex crosses)
    py scripts/local_db.py backup          save a copy of the database now (also runs daily by itself)

Uses only the standard library. The installer file is downloaded by hand once (see the message printed).
"""

from __future__ import annotations

import datetime as dt
import os
import re
import secrets
import subprocess
import sys
import time
from pathlib import Path

from host_web import CLOSE_WEB, ENV_FILE, INFRA, ROOT, SERVER_TASK, TASK, VENV, powershell, settings, write_settings
from server_setup import CLOSE as CLOSE_SERVER

PG_DIR = Path(r"C:\PostgreSQL\16")
PSQL = PG_DIR / "bin" / "psql.exe"
PG_DUMP = PG_DIR / "bin" / "pg_dump.exe"
LOCAL_ENV = INFRA / "local_db.env"  # the database passwords: never commit, never share
BACKUPS = Path(r"C:\KT5-backups")
KEEP_DAYS = 14
BACKUP_TASK = "KT5 backup"


def local_settings() -> dict[str, str]:
    if not LOCAL_ENV.is_file():
        return {}
    return dict(re.findall(r"^(KT5_[A-Z0-9_]+)=(.*)$", LOCAL_ENV.read_text(encoding="utf-8-sig"), re.MULTILINE))


def find_installer() -> Path | None:
    places = [Path(os.environ.get("USERPROFILE", "")) / "Downloads", INFRA / "bin"]
    found = [f for p in places if p.is_dir() for f in p.glob("postgresql-16*-windows-x64.exe")]
    return max(found, key=lambda f: f.stat().st_mtime) if found else None


def psql(sql: str, password: str, database: str = "postgres", user: str = "postgres") -> subprocess.CompletedProcess:
    env = os.environ | {"PGPASSWORD": password}
    return subprocess.run([str(PSQL), "-h", "127.0.0.1", "-U", user, "-d", database, "-v", "ON_ERROR_STOP=1",
                           "-tAc", sql], env=env, capture_output=True, text=True, check=False)


def install_postgres(saved: dict[str, str]) -> bool:
    if PSQL.is_file():
        return True
    installer = find_installer()
    if installer is None:
        print("FAILED: the PostgreSQL installer was not found.")
        print("On this server open https://www.enterprisedb.com/downloads/postgres-postgresql-downloads")
        print("and download PostgreSQL version 16 for Windows x86-64 (a file of about 350 MB).")
        print("Leave it in the Downloads folder, then run this again.")
        return False
    password = saved.get("KT5_PG_SUPER_PASSWORD") or secrets.token_hex(16)
    LOCAL_ENV.write_text(f"KT5_PG_SUPER_PASSWORD={password}\n", encoding="utf-8")
    print(f"Installing PostgreSQL from {installer.name} (a few minutes)...", flush=True)
    code = subprocess.call([str(installer), "--mode", "unattended", "--unattendedmodeui", "none",
                            "--superpassword", password, "--serverport", "5432", "--prefix", str(PG_DIR),
                            "--datadir", str(PG_DIR / "data"), "--servicename", "postgresql-kt5",
                            "--enable-components", "server,commandlinetools",
                            "--disable-components", "pgAdmin,stackbuilder"])
    if code != 0 or not PSQL.is_file():
        print(f"FAILED: the installer stopped (code {code}).")
        return False
    return True


def wait_ready(password: str) -> bool:
    for _ in range(60):
        if psql("select 1", password).returncode == 0:
            return True
        time.sleep(2)
    print("FAILED: PostgreSQL did not start.")
    return False


def create_database(saved: dict[str, str]) -> dict[str, str] | None:
    password = saved["KT5_PG_SUPER_PASSWORD"]
    owner_pw = saved.get("KT5_DB_OWNER_PASSWORD") or secrets.token_hex(24)
    app_pw = saved.get("KT5_APP_DB_PASSWORD") or secrets.token_hex(24)
    steps = [
        "alter system set listen_addresses = 'localhost'",  # never reachable from the internet
        "alter system set max_connections = 200",
        ("do $$ begin if not exists (select 1 from pg_roles where rolname='kt5') then "
         f"create role kt5 login createrole password '{owner_pw}'; "
         f"else alter role kt5 password '{owner_pw}'; end if; end $$"),
    ]
    for sql in steps:
        done = psql(sql, password)
        if done.returncode != 0:
            print("FAILED:", done.stderr.strip()[-300:])
            return None
    if psql("select 1 from pg_database where datname='kt5'", password).stdout.strip() != "1":
        done = psql("create database kt5 owner kt5", password)
        if done.returncode != 0:
            print("FAILED:", done.stderr.strip()[-300:])
            return None
    saved = saved | {"KT5_DB_OWNER_PASSWORD": owner_pw, "KT5_APP_DB_PASSWORD": app_pw}
    LOCAL_ENV.write_text("".join(f"{k}={v}\n" for k, v in saved.items()), encoding="utf-8")
    subprocess.call(["powershell", "-NoProfile", "-Command", "Restart-Service postgresql-kt5"])  # settings above
    return saved if wait_ready(password) else None


def owner_env(saved: dict[str, str]) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("KT5_")}
    env |= {"KT5_ENV": "dev",
            "KT5_DATABASE_URL": f"postgresql+asyncpg://kt5:{saved['KT5_DB_OWNER_PASSWORD']}@127.0.0.1:5432/kt5",
            "KT5_APP_DB_PASSWORD": saved["KT5_APP_DB_PASSWORD"]}
    return env


def migrate() -> int:
    saved = local_settings()
    if "KT5_DB_OWNER_PASSWORD" not in saved:
        print("FAILED: run 'Move database to this server' first.")
        return 1
    env = owner_env(saved)
    for title, command in (("Updating the tables", ["alembic", "upgrade", "head"]),
                           ("Updating the restricted user", ["app.db.provision"])):
        print(f"{title}...", flush=True)
        if subprocess.call([str(VENV / "python.exe"), "-m", *command], cwd=ROOT / "backend", env=env):
            print("FAILED: see the lines above.")
            return 1
    print("SUCCESS: the database is up to date.")
    return 0


def point_kt5_at_it(saved: dict[str, str]) -> None:
    url = f"postgresql+asyncpg://kt5_app:{saved['KT5_APP_DB_PASSWORD']}@127.0.0.1:5432/kt5"
    write_settings({"KT5_DATABASE_URL": url})
    lines = [x for x in ENV_FILE.read_text(encoding="utf-8-sig").splitlines()
             if not x.startswith("KT5_DATABASE_CA_FILE=")]  # the Supabase certificate no longer applies
    ENV_FILE.write_text("\n".join(lines) + "\n", encoding="utf-8")


def schedule_backup() -> None:
    BACKUPS.mkdir(parents=True, exist_ok=True)
    script = Path(__file__).resolve()
    subprocess.call(["schtasks", "/Create", "/F", "/TN", BACKUP_TASK, "/SC", "DAILY", "/ST", "03:00",
                     "/RU", "SYSTEM", "/RL", "HIGHEST", "/TR",
                     f'"{VENV / "python.exe"}" "{script}" backup'], stdout=subprocess.DEVNULL)


def backup() -> int:
    saved = local_settings()
    if "KT5_DB_OWNER_PASSWORD" not in saved:
        print("No database to save.")
        return 1
    BACKUPS.mkdir(parents=True, exist_ok=True)
    target = BACKUPS / f"kt5-{dt.datetime.now(dt.timezone.utc):%Y%m%d-%H%M}.dump"
    env = os.environ | {"PGPASSWORD": saved["KT5_DB_OWNER_PASSWORD"]}
    code = subprocess.call([str(PG_DUMP), "-h", "127.0.0.1", "-U", "kt5", "-Fc", "-f", str(target), "kt5"], env=env)
    if code != 0:
        print("FAILED: the backup could not be made.")
        return 1
    for old in BACKUPS.glob("kt5-*.dump"):
        if time.time() - old.stat().st_mtime > KEEP_DAYS * 86400:
            old.unlink()
    print(f"SUCCESS: saved {target} ({target.stat().st_size // 1024} KB)")
    return 0


def restart_everything() -> None:
    for name, close in ((TASK, CLOSE_WEB), (SERVER_TASK, CLOSE_SERVER)):
        powershell("Stop-ScheduledTask -TaskName $env:T_NAME -ErrorAction SilentlyContinue; " + close, T_NAME=name)
    subprocess.call("taskkill /F /IM caddy.exe /IM redis-server.exe", shell=True,
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    time.sleep(3)
    for name in (TASK, SERVER_TASK):
        powershell("Start-ScheduledTask -TaskName $env:T_NAME -ErrorAction SilentlyContinue", T_NAME=name)


def install() -> int:
    if not (VENV / "python.exe").is_file() or not ENV_FILE.is_file():
        print("FAILED: run 'Set up server' and 'Host website on this server' first.")
        return 1
    saved = local_settings()
    print("This makes a NEW, EMPTY database on this server. Your Supabase data is not touched.")
    if not install_postgres(saved):
        return 1
    saved = local_settings()
    if not wait_ready(saved["KT5_PG_SUPER_PASSWORD"]):
        return 1
    saved = create_database(saved)
    if saved is None:
        return 1
    if migrate():
        return 1
    point_kt5_at_it(saved)
    schedule_backup()
    backup()
    restart_everything()
    print("\nSUCCESS: KT5 now uses the database on this server. It is empty: next create the administrator.")
    return 0


def run_with_app_env(*args: str) -> int:
    env = {k: v for k, v in os.environ.items() if not k.startswith("KT5_")} | settings()
    return subprocess.call([str(VENV / "python.exe"), *args], cwd=ROOT / "backend", env=env)


def admin() -> int:
    saved = local_settings()
    email = input("Administrator email: ").strip()
    if "@" not in email:
        print("That is not an email address.")
        return 2
    print("Choose a password for this administrator (at least 5 characters). Nothing appears while you type.")
    return subprocess.call([str(VENV / "python.exe"), "-m", "app.cli", "create-admin", email],
                           cwd=ROOT / "backend", env=owner_env(saved))


def symbols() -> int:
    env = {k: v for k, v in os.environ.items() if not k.startswith("KT5_")} | settings() | {"KT5_ENV": "dev"}
    return subprocess.call([str(VENV / "python.exe"), str(ROOT / "scripts" / "add_symbols.py"), "--local"],
                           cwd=ROOT / "backend", env=env)


if __name__ == "__main__":
    command = sys.argv[1] if len(sys.argv) > 1 else "install"
    sys.exit({"install": install, "migrate": migrate, "admin": admin, "symbols": symbols,
              "backup": backup}[command]())
