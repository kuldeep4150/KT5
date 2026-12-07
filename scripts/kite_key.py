"""Create the key for the Zerodha Kite price feed ("kite-feed-1").

This is a separate key from the MT5 one, so your MT5 bridge keeps working.
Run it with 'Create Kite key.cmd'.
"""
import json
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import run_local_services as r  # noqa: E402

SOURCE = "kite-feed-1"


def main() -> int:
    path = r.ROOT / "infra" / "gateway.env"
    if not path.is_file():
        print("Run 'Start KT5 services' once first.")
        return 2
    env = r.environment(path)
    print("Kite key: contacting the database, please wait...", flush=True)

    def cli(*args: str) -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, "-m", "app.gateway.cli", *args], cwd=r.ROOT / "backend",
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
    saved = r.ROOT / "infra" / "kite.env"  # the feed reads its KT5 key from here: keep it in step
    try:
        data = json.loads(saved.read_text(encoding="utf-8-sig"))
        data["KT5_BRIDGE_KEY"] = key[1]
        saved.write_text(json.dumps(data), encoding="utf-8")
        print("The price feed's saved key was updated too.")
    except (OSError, ValueError):
        pass
    print("SUCCESS: the key is also copied to your clipboard (paste it with Ctrl+V).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
