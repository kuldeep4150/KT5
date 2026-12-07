"""Hosts the KT5 website on this Windows server (instead of Render): Redis, the website, HTTPS.

    py scripts/host_web.py            set up everything, then start (safe to run again)
    py scripts/host_web.py status     what is running
    py scripts/host_web.py run        (used by Windows) keep Redis, the website and Caddy running

Uses only the standard library. Settings come from infra/gateway.env (made by "Set up server").
"""

from __future__ import annotations

import getpass
import json
import logging
import logging.handlers
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.request
import zipfile
from pathlib import Path

from server_setup import CLOSE as CLOSE_SERVER
from server_setup import REGISTER

ROOT = Path(__file__).resolve().parents[1]
INFRA = ROOT / "infra"
BIN = INFRA / "bin"
ENV_FILE = INFRA / "gateway.env"
VENV = ROOT / "backend" / ".venv" / "Scripts"
DOMAIN = "kt5fx.site"
TASK = "KT5 web"
SERVER_TASK = "KT5 server"
LOCK_PORT = 7399
REDIS_URL = "redis://127.0.0.1:6379/0"
REDIS_ZIP = "https://github.com/tporadowski/redis/releases/download/v5.0.14.1/Redis-x64-5.0.14.1.zip"
CADDY_ZIP = "https://github.com/caddyserver/caddy/releases/download/v2.8.4/caddy_2.8.4_windows_amd64.zip"
# the website process and this supervisor, so a restart never leaves the old one holding port 8000
CLOSE_WEB = (r"Get-CimInstance Win32_Process | Where-Object { $_.Name -like 'python*' -and "
             r"$_.CommandLine -match 'app\.webserver|host_web\.py.+run' } | "
             r"ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }")
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
log = logging.getLogger("kt5.web")


def run(command: str, cwd: Path | None = None) -> int:
    return subprocess.call(command, shell=True, cwd=cwd)


def powershell(script: str, **values: str) -> int:
    return subprocess.call(["powershell", "-NoProfile", "-Command", script], env=os.environ | values)


def download(url: str, target: Path) -> None:
    print(f"Downloading {url.rsplit('/', 1)[-1]} ...", flush=True)
    target.parent.mkdir(parents=True, exist_ok=True)
    with urllib.request.urlopen(url, timeout=120) as answer, open(target, "wb") as out:
        shutil.copyfileobj(answer, out)


def fetch_tools() -> bool:
    try:
        if not (BIN / "redis" / "redis-server.exe").is_file():
            download(REDIS_ZIP, BIN / "redis.zip")
            with zipfile.ZipFile(BIN / "redis.zip") as z:
                z.extractall(BIN / "redis")
            (BIN / "redis.zip").unlink()
        if not (BIN / "caddy.exe").is_file():
            download(CADDY_ZIP, BIN / "caddy.zip")
            with zipfile.ZipFile(BIN / "caddy.zip") as z:
                z.extract("caddy.exe", BIN)
            (BIN / "caddy.zip").unlink()
    except OSError as error:
        print(f"FAILED: download problem: {error}")
        return False
    return True


def settings() -> dict[str, str]:
    text = ENV_FILE.read_text(encoding="utf-8-sig")
    return {k: v.strip() for k, v in re.findall(r"^(KT5_[A-Z0-9_]+)=(.*)$", text, re.MULTILINE)}


def write_settings(values: dict[str, str]) -> None:
    lines = ENV_FILE.read_text(encoding="utf-8-sig").splitlines()
    seen: set[str] = set()
    out = []
    for line in lines:
        key = line.split("=", 1)[0]
        if key in values:
            out.append(f"{key}={values[key]}")
            seen.add(key)
        else:
            out.append(line)
    out += [f"{k}={v}" for k, v in values.items() if k not in seen]
    ENV_FILE.write_text("\n".join(out) + "\n", encoding="utf-8")


def configure() -> bool:
    if not ENV_FILE.is_file():
        print("FAILED: infra\\gateway.env is missing. Run 'Set up server' first.")
        return False
    have = settings()
    values = {
        "KT5_REDIS_URL": REDIS_URL,
        "KT5_ALLOWED_ORIGINS": json.dumps([f"https://{DOMAIN}"]),
        "KT5_TRUSTED_PROXY_HOPS": "1",  # Caddy, straight in front
        "KT5_WEB_DIR": str(ROOT / "frontend" / "dist"),
        "KT5_DB_POOL_SIZE": "5",
        "KT5_DB_MAX_OVERFLOW": "3",
    }
    mfa = have.get("KT5_MFA_KEY", "")
    if len(mfa) < 32:
        print("\nThe website needs the same two-step sign-in key it had on Render, or people who use an")
        print("authenticator app are locked out. In Render open kt5-web > Environment > the group")
        print("kt5-shared, and copy the value of KT5_MFA_KEY. Right-click here to paste it, then")
        print("press Enter. Nothing appears; that is normal. (Press Enter alone if you never used it.)")
        mfa = re.sub(r"[\x00-\x20\x7f]", "", getpass.getpass("KT5_MFA_KEY: "))
        if mfa and len(mfa) < 32:
            print("That is too short: it should be 64 characters. Run this again.")
            return False
        if mfa:
            values["KT5_MFA_KEY"] = mfa
    write_settings(values)
    return True


def build_web() -> bool:
    web = ROOT / "frontend"
    print("\nBuilding the website screens (a few minutes)...", flush=True)
    if run("npm ci --no-audit --no-fund", web) or run("npm run build", web):
        print("FAILED: the website could not be built.")
        return False
    return (web / "dist" / "index.html").is_file()


def write_caddyfile() -> None:
    (INFRA / "Caddyfile").write_text(
        f"{DOMAIN}, www.{DOMAIN} {{\n"
        "    encode gzip\n"
        "    reverse_proxy 127.0.0.1:8000\n"
        "}\n", encoding="utf-8")


def firewall() -> None:
    for port in (80, 443):
        subprocess.call(["netsh", "advfirewall", "firewall", "delete", "rule", f"name=KT5 web {port}"],
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        subprocess.call(["netsh", "advfirewall", "firewall", "add", "rule", f"name=KT5 web {port}",
                         "dir=in", "action=allow", "protocol=TCP", f"localport={port}"],
                        stdout=subprocess.DEVNULL)


def restart_gateway_task() -> None:
    """The price programs must use the new Redis too."""
    powershell("Stop-ScheduledTask -TaskName $env:T_NAME -ErrorAction SilentlyContinue; " + CLOSE_SERVER,
               T_NAME=SERVER_TASK)
    time.sleep(3)
    powershell("Start-ScheduledTask -TaskName $env:T_NAME -ErrorAction SilentlyContinue", T_NAME=SERVER_TASK)


def install() -> int:
    if not (VENV / "python.exe").is_file():
        print("FAILED: run 'Set up server' first (it prepares Python).")
        return 1
    if not configure() or not fetch_tools() or not build_web():
        return 1
    write_caddyfile()
    firewall()
    powershell("Stop-ScheduledTask -TaskName $env:T_NAME -ErrorAction SilentlyContinue; " + CLOSE_WEB, T_NAME=TASK)
    subprocess.call("taskkill /F /IM caddy.exe /IM redis-server.exe", shell=True,
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    time.sleep(2)
    if powershell(REGISTER, T_NAME=TASK, T_EXE=str(VENV / "pythonw.exe"),
                  T_ARGS=f'"{Path(__file__).resolve()}" run', T_DIR=str(ROOT)):
        print("FAILED: Windows did not accept the task. Right-click this file, 'Run as administrator'.")
        return 1
    restart_gateway_task()
    print(f"\nSUCCESS: the website is starting. Open https://{DOMAIN}/ in about one minute.")
    print("The first start gets the HTTPS certificate: the address must already point to this server.")
    return 0


def environment() -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("KT5_")}
    env.update(settings())
    env |= {"PYTHONUNBUFFERED": "1", "PYTHONIOENCODING": "utf-8"}
    return env


def forward(name: str, stream) -> None:
    for line in stream:
        log.info(f"[{name}] {line.rstrip()}")


def serve() -> int:
    lock = socket.socket()
    try:
        lock.bind(("127.0.0.1", LOCK_PORT))
    except OSError:
        return 1  # already running
    logs = INFRA / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    handler = logging.handlers.RotatingFileHandler(logs / "web.log", maxBytes=2_000_000, backupCount=3,
                                                   encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(message)s"))
    log.addHandler(handler)
    log.setLevel(logging.INFO)
    env = environment()
    python = str(VENV / "python.exe")
    redis_dir = BIN / "redis"
    commands = {
        "redis": ([str(redis_dir / "redis-server.exe"), "--port", "6379", "--bind", "127.0.0.1",
                   "--save", "", "--appendonly", "no", "--maxmemory", "256mb", "--maxmemory-policy", "noeviction"],
                  redis_dir),
        "web": ([python, "-m", "app.webserver"], ROOT / "backend"),
        "caddy": ([str(BIN / "caddy.exe"), "run", "--config", str(INFRA / "Caddyfile"), "--adapter", "caddyfile"],
                  INFRA),
    }
    running: dict[str, subprocess.Popen] = {}
    restart_at = dict.fromkeys(commands, 0.0)
    log.info(f"{time.ctime()} KT5 web started")
    try:
        while True:
            now = time.monotonic()
            for name, (argv, cwd) in commands.items():
                process = running.get(name)
                if process is not None and process.poll() is not None:
                    log.info(f"{time.ctime()} {name} stopped (exit {process.returncode}): restarting")
                    del running[name]
                    restart_at[name] = now + 5
                elif process is None and now >= restart_at[name]:
                    process = subprocess.Popen(argv, cwd=cwd, env=env, stdout=subprocess.PIPE,
                                               stderr=subprocess.STDOUT, text=True, encoding="utf-8",
                                               errors="replace", creationflags=NO_WINDOW)
                    running[name] = process
                    threading.Thread(target=forward, args=(name, process.stdout), daemon=True).start()
            time.sleep(1)
    finally:
        for process in running.values():
            if process.poll() is None:
                process.kill()
        lock.close()


def status() -> int:
    for name, port in (("Redis", 6379), ("Website", 8000), ("Caddy (HTTPS)", 443)):
        with socket.socket() as probe:
            probe.settimeout(2)
            print(f"{name}:", "running" if probe.connect_ex(("127.0.0.1", port)) == 0 else "NOT RUNNING")
    try:
        with urllib.request.urlopen("http://127.0.0.1:8000/health", timeout=10) as answer:
            print("Website answers:", answer.status)
    except OSError as error:
        print("Website answers: NO", error)
    log_file = INFRA / "logs" / "web.log"
    if log_file.is_file():
        print("\nLatest log lines:")
        print("\n".join(log_file.read_text(encoding="utf-8", errors="replace").splitlines()[-20:]))
    return 0


if __name__ == "__main__":
    command = sys.argv[1] if len(sys.argv) > 1 else "install"
    sys.exit({"install": install, "status": status, "run": serve}[command]())
