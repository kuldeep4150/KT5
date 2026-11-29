"""Runs the KT5 programs that Render's free plan can't: price gateway, trigger, risk, maintenance.

    python scripts/run_local_services.py           start all four and keep them running
    python scripts/run_local_services.py admin     create the first back-office administrator
    python scripts/run_local_services.py mt5-key   create (or replace) the key the MT5 bridge signs in with
    python scripts/run_local_services.py reset-mfa switch off a user's two-step sign-in (lost phone)

Settings are kept in infra/gateway.env (ignored by Git). It is created on the first run from
infra/owner.env plus the Render Key Value address, which is asked for once.
"""

from __future__ import annotations

import getpass
import json
import os
import re
import secrets
import socket
import subprocess
import sys
import time
from pathlib import Path

from render_database_url import build
from setup_database import ROOT

PROGRAMS = ("app.gateway", "app.engine.worker", "app.risk.worker", "app.maintenance")
LOCK_PORT = 7398  # held while running, so the workers can't be started twice
RESTART_DELAY_S = 5
SOURCE = "mt5-feed-1"  # the name the MT5 bridge signs in with


def create_settings(path: Path) -> bool:
    print("First start: a few settings are needed.\n")
    print("In Render open kt5-redis and copy the EXTERNAL connection address (it starts with")
    print("rediss://). Right-click here to paste it, then press Enter. Nothing appears; that is normal.")
    redis = getpass.getpass("Key Value external address: ").strip()
    if not re.fullmatch(r"rediss://\S+", redis):
        print("That is not an external address: it must start with rediss://")
        return False
    site = input("\nWebsite address [https://kt5-web.onrender.com]: ").strip().rstrip("/")
    site = site or "https://kt5-web.onrender.com"
    values = {
        "KT5_ENV": "prod", "KT5_DATABASE_URL": build(), "KT5_REDIS_URL": redis,
        "KT5_JWT_SECRET": secrets.token_hex(32), "KT5_ALLOWED_ORIGINS": json.dumps([site]),
        "KT5_GATEWAY_HOST": "127.0.0.1", "KT5_GATEWAY_ALLOW_PLAINTEXT": "true",
        "KT5_DB_POOL_SIZE": "3", "KT5_DB_MAX_OVERFLOW": "2",
        "KT5_TICK_RETENTION_DAYS": "7",  # the free database is small
    }
    certificate = ROOT / "infra" / "certs" / "supabase.crt"
    if certificate.is_file():
        values["KT5_DATABASE_CA_FILE"] = str(certificate)
    path.write_text("".join(f"{k}={v}\n" for k, v in values.items()), encoding="utf-8")
    print(f"Saved to {path}\n")
    return True


def environment(path: Path) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("KT5_")}
    for key, value in re.findall(r"^(KT5_[A-Z0-9_]+)=(.+)$", path.read_text(encoding="utf-8-sig"), re.M):
        env[key] = value.strip()
    return env


def start(module: str, env: dict[str, str]) -> subprocess.Popen:
    print(f"--- starting {module}", flush=True)
    return subprocess.Popen([sys.executable, "-m", module], cwd=ROOT / "backend", env=env)


def supervise(env: dict[str, str]) -> int:
    lock = socket.socket()
    try:
        lock.bind(("127.0.0.1", LOCK_PORT))
    except OSError:
        print("KT5 services are already running in another window.")
        return 1
    running: dict[str, subprocess.Popen] = {}
    restart_at = dict.fromkeys(PROGRAMS, 0.0)
    print("Keep this window open. Press Ctrl+C to stop.\n", flush=True)
    try:
        while True:
            for module in PROGRAMS:
                process = running.get(module)
                if process is not None and process.poll() is not None:
                    print(f"--- {module} stopped (exit {process.returncode}): "
                          f"restarting in {RESTART_DELAY_S} s", flush=True)
                    del running[module]
                    restart_at[module] = time.monotonic() + RESTART_DELAY_S
                elif process is None and time.monotonic() >= restart_at[module]:
                    running[module] = start(module, env)
            time.sleep(0.5)
    except KeyboardInterrupt:
        print("\nStopping...")
        return 0
    finally:
        # Ctrl+C reaches the programs too: give them time to finish before forcing it
        deadline = time.monotonic() + 15
        for process in running.values():
            try:
                process.wait(max(0.1, deadline - time.monotonic()))
            except (subprocess.TimeoutExpired, KeyboardInterrupt):
                process.kill()
        lock.close()


def create_admin() -> int:
    # needs only the database, so it works before the Key Value address is known
    env = {k: v for k, v in os.environ.items() if not k.startswith("KT5_")}
    env |= {"KT5_ENV": "dev", "KT5_DATABASE_URL": build()}
    email = input("Administrator email: ").strip()
    if "@" not in email:
        print("That is not an email address.")
        return 2
    print("Choose a password for this administrator. Nothing appears while you type.")
    return subprocess.call([sys.executable, "-m", "app.cli", "create-admin", email],
                           cwd=ROOT / "backend", env=env)


def reset_mfa() -> int:
    env = {k: v for k, v in os.environ.items() if not k.startswith("KT5_")}
    env |= {"KT5_ENV": "dev", "KT5_DATABASE_URL": build()}
    print("Only do this after checking that the person asking really owns the account.")
    email = input("Email of the user: ").strip()
    if "@" not in email:
        print("That is not an email address.")
        return 2
    return subprocess.call([sys.executable, "-m", "app.cli", "reset-mfa", email], cwd=ROOT / "backend", env=env)


def mt5_key(path: Path) -> int:
    if not path.is_file():
        print("Run 'Start KT5 services' once first.")
        return 2
    env = environment(path)
    print("KT5 MT5 key: contacting the database, please wait...", flush=True)

    def cli(*args: str) -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, "-m", "app.gateway.cli", *args], cwd=ROOT / "backend",
                              env=env, capture_output=True, text=True)

    listed = cli("list")
    if listed.returncode != 0:
        print(listed.stderr[-600:])
        return 1
    if re.search(rf"\s{SOURCE}\s", listed.stdout):
        print(f"A key for {SOURCE} already exists. A new one stops the old one working.")
        if input("Type YES to replace it: ").strip() != "YES":
            return 0
        done = cli("rotate-key", SOURCE)
    else:
        done = cli("create-source", SOURCE, "--cidr", "127.0.0.1/32")
    key = re.search(r"api key: ([!-~]+)", done.stdout)
    if done.returncode != 0 or not key:
        print(done.stderr[-600:])
        print("FAILED: no key was shown. Send the lines above to get help.")
        return done.returncode or 1
    print(done.stdout)
    subprocess.run("clip", input=key[1], text=True, check=False)
    print("SUCCESS: the key is also copied. In MT5, click the InpApiKey value and press Ctrl+V.")
    return 0


def main(argv: list[str]) -> int:
    if "admin" in argv:
        return create_admin()
    if "reset-mfa" in argv:
        return reset_mfa()
    given = [a for a in argv if a.endswith(".env")]
    path = Path(given[0]) if given else ROOT / "infra" / "gateway.env"
    if "mt5-key" in argv:
        return mt5_key(path)
    if not path.is_file() and not create_settings(path):
        return 2
    return supervise(environment(path))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
