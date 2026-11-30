"""Prepares a Windows server to run MT5 and the KT5 programs by itself.

    py scripts/server_setup.py           install, then start (safe to run again)
    py scripts/server_setup.py status    what is running, and the latest log lines
    py scripts/server_setup.py stop      stop, and don't start again until set up again

Uses only the standard library: it runs before the backend's packages exist.
"""

from __future__ import annotations

import os
import socket
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
VENV = ROOT / "backend" / ".venv" / "Scripts"
RUNNER = ROOT / "scripts" / "run_local_services.py"
TASK = "KT5 server"
LOCK_PORT = 7398

# ending the task can leave the gateway it started running, still holding its port
CLOSE = (r"Get-CimInstance Win32_Process | Where-Object { $_.Name -like 'python*' -and "
         r"$_.CommandLine -match 'app\.(gateway|engine|risk|maintenance)|run_local_services\.py.+server' } | "
         r"ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }")

# values arrive as environment variables, so no path needs quoting inside the script
REGISTER = r"""
$ErrorActionPreference = 'Stop'
$user = "$env:USERDOMAIN\$env:USERNAME"
$action = New-ScheduledTaskAction -Execute $env:T_EXE -Argument $env:T_ARGS -WorkingDirectory $env:T_DIR
$atLogon = New-ScheduledTaskTrigger -AtLogOn -User $user
$again = New-ScheduledTaskTrigger -Once -At (Get-Date) -RepetitionInterval (New-TimeSpan -Minutes 5)
$settings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Seconds 0) `
    -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable
$who = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive
Register-ScheduledTask -TaskName $env:T_NAME -Action $action -Trigger $atLogon, $again -Settings $settings `
    -Principal $who -Force | Out-Null
Start-ScheduledTask -TaskName $env:T_NAME
"""


def powershell(script: str, **values: str) -> int:
    env = os.environ | values | {"T_NAME": TASK}
    return subprocess.call(["powershell", "-NoProfile", "-Command", script], env=env)


def find_terminal() -> str | None:
    found: list[Path] = []
    for base in (os.environ.get("ProgramFiles"), os.environ.get("ProgramFiles(x86)")):
        if base:
            found += sorted(Path(base).glob("*/terminal64.exe"))
    for number, path in enumerate(found, 1):
        print(f"  {number}. {path}")
    print("Type the number of your MT5, or paste the full path of terminal64.exe, then press Enter.")
    answer = input("MT5: ").strip().strip('"')
    if answer.isdigit() and 0 < int(answer) <= len(found):
        return str(found[int(answer) - 1])
    return answer if answer.lower().endswith("terminal64.exe") and Path(answer).is_file() else None


def install() -> int:
    if sys.version_info < (3, 12):  # noqa: UP036  (a new server may have an older Python)
        print("Install Python 3.12 or newer from python.org first.")
        return 2
    python = str(VENV / "python.exe")
    if not Path(python).is_file():
        print("Preparing Python...", flush=True)
        subprocess.check_call([sys.executable, "-m", "venv", str(VENV.parent)])
    print("Installing the KT5 packages (a few minutes)...", flush=True)
    if subprocess.call([python, "-m", "pip", "install", "--quiet", "--disable-pip-version-check",
                        "-r", str(ROOT / "backend" / "requirements.lock")]):
        print("FAILED: the packages could not be installed.")
        return 1
    if subprocess.call([python, str(RUNNER), "settings"]):
        return 1
    print("\nChecking the connections...", flush=True)
    if subprocess.call([python, str(RUNNER), "check"]):
        print("FAILED. For Key Value, add this server's public IP address in Render, then run this again.")
        print("For wrong addresses, delete infra\\gateway.env and run this again.")
        return 1
    print("\nWhere is MetaTrader 5? Install your broker's MT5 first.")
    terminal = find_terminal()
    if terminal is None:
        print("FAILED: that is not terminal64.exe. Run this again.")
        return 2
    powershell("Stop-ScheduledTask -TaskName $env:T_NAME -ErrorAction SilentlyContinue; " + CLOSE)
    if powershell(REGISTER, T_EXE=str(VENV / "pythonw.exe"), T_ARGS=f'"{RUNNER}" server --mt5 "{terminal}"',
                  T_DIR=str(ROOT)):
        print("FAILED: Windows did not accept the task. Right-click this file, 'Run as administrator'.")
        return 1
    print("\nSUCCESS: MT5 and the KT5 programs now start by themselves when this server signs in.")
    return 0


def status() -> int:
    powershell("$t = Get-ScheduledTask -TaskName $env:T_NAME -ErrorAction SilentlyContinue; "
               "if ($t) { 'Auto-start: ' + $t.State } else { 'Auto-start: NOT SET UP' }")
    with socket.socket() as probe:
        try:
            probe.bind(("127.0.0.1", LOCK_PORT))
            print("KT5 programs: NOT RUNNING")
        except OSError:
            print("KT5 programs: running")
    tasks = subprocess.run(["tasklist", "/FI", "IMAGENAME eq terminal64.exe", "/NH"], capture_output=True, text=True)
    print("MT5:", "running" if "terminal64.exe" in tasks.stdout.lower() else "NOT RUNNING")
    log = ROOT / "infra" / "logs" / "server.log"
    if log.is_file():
        print("\nLatest log lines:")
        print("\n".join(log.read_text(encoding="utf-8", errors="replace").splitlines()[-15:]))
    return 0


def stop() -> int:
    code = powershell("Disable-ScheduledTask -TaskName $env:T_NAME | Out-Null; "
                      "Stop-ScheduledTask -TaskName $env:T_NAME; " + CLOSE)
    print("Stopped. Run 'Set up server' to start again." if code == 0 else "FAILED: it may not be set up.")
    return code


if __name__ == "__main__":
    command = sys.argv[1] if len(sys.argv) > 1 else "install"
    sys.exit({"install": install, "status": status, "stop": stop}[command]())
