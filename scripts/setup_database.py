"""One-step hosted database setup: asks for the database password, then creates the tables and the
restricted role. Settings come from infra/owner.env (or the file given as the first argument).

The owner password is used for this run only and is never written or printed. The restricted role's
password is generated if the settings file has none, and saved there (the file is ignored by Git).
"""

from __future__ import annotations

import getpass
import os
import re
import secrets
import subprocess
import sys
from pathlib import Path
from urllib.parse import quote

ROOT = Path(__file__).resolve().parents[1]
URL_LINE = re.compile(r"^KT5_DATABASE_URL=(postgresql\+asyncpg://)([^:@/\r\n]+):(.*)@([^@\r\n]+)$", re.M)


def friendly(output: str) -> str:
    if "password authentication failed" in output or "InvalidPasswordError" in output:
        return "The database password was not accepted. Reset it in Supabase if you are unsure, then run this again."
    if "getaddrinfo failed" in output or "ConnectionRefused" in output or "TimeoutError" in output:
        return "The database could not be reached. Check your internet connection and that the project is running."
    return "Setup stopped with an error. Send the lines above to get help (they contain no password)."


def main(env_file: Path) -> int:
    if not env_file.is_file():
        print(f"Settings file not found: {env_file}")
        return 2
    text = env_file.read_text(encoding="utf-8-sig")
    url = URL_LINE.search(text)
    if not url:
        print(f"KT5_DATABASE_URL in {env_file} is not in the expected form.")
        return 2
    print("KT5 database setup")
    print(f"Database user: {url[2]}\nServer:        {url[4].split('/')[0]}\n")
    print("Type or paste (right-click) your Supabase DATABASE password, then press Enter.")
    print("Nothing appears while you type. That is normal.")
    password = getpass.getpass("Database password: ").strip()
    if not password:
        print("No password entered.")
        return 2

    found = re.search(r"^KT5_APP_DB_PASSWORD=(.*)$", text, re.M)
    app_password = found[1].strip() if found else ""
    if len(app_password) < 16:
        app_password = secrets.token_hex(24)
        line = f"KT5_APP_DB_PASSWORD={app_password}"
        text = text[: found.start()] + line + text[found.end() :] if found else f"{text.rstrip()}\n{line}\n"
        env_file.write_text(text, encoding="utf-8")

    encoded = quote(password, safe="")
    env = {k: v for k, v in os.environ.items() if not k.startswith("KT5_")}
    for key, value in re.findall(r"^(KT5_[A-Z0-9_]+)=(.+)$", text, re.M):
        env[key] = value.strip()
    env["KT5_DATABASE_URL"] = f"{url[1]}{url[2]}:{encoded}@{url[4].strip()}"
    env["KT5_APP_DB_PASSWORD"] = app_password
    certificate = ROOT / "infra" / "certs" / "supabase.crt"
    if certificate.is_file():
        env.setdefault("KT5_DATABASE_CA_FILE", str(certificate))

    for title, command in (("Creating the tables", ["alembic", "upgrade", "head"]),
                           ("Creating the restricted user", ["app.db.provision"])):
        print(f"\n{title}...")
        run = subprocess.run([sys.executable, "-m", *command], cwd=ROOT / "backend", env=env,
                             capture_output=True, text=True, errors="replace")
        if run.returncode != 0:
            output = run.stdout + run.stderr
            for secret in (password, encoded, app_password):
                output = output.replace(secret, "<hidden>")
            print("\n".join(output.strip().splitlines()[-8:]))
            print(f"\nFAILED. {friendly(output)}")
            return 1
        print("done")
    print("\nSUCCESS: the database is ready.")
    print(f"The restricted user's password is saved in {env_file} (Render will need it).")
    return 0


if __name__ == "__main__":
    sys.exit(main(Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "infra" / "owner.env"))
