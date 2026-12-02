"""Daily Zerodha Kite login for the KT5 price feed.

Run it with 'Kite login.cmd'. The first time it asks for your API key, API secret and
the KT5 key (from 'Create Kite key.cmd'); they are saved in infra/kite.env on this
computer only (never uploaded to Git). After that it only needs today's Zerodha login.
"""
from __future__ import annotations

import json
import sys
from datetime import date
from pathlib import Path
from urllib.parse import parse_qs, urlparse

SAVED = Path(__file__).resolve().parents[2] / "infra" / "kite.env"


def main() -> int:
    from kiteconnect import KiteConnect

    data = json.loads(SAVED.read_text()) if SAVED.is_file() else {}
    for field, label in (("KITE_API_KEY", "Kite API key"), ("KITE_API_SECRET", "Kite API secret"),
                         ("KT5_BRIDGE_KEY", "KT5 key (starts with kt5b_)")):
        if not data.get(field):
            data[field] = input(f"Paste your {label}: ").strip()
    SAVED.parent.mkdir(exist_ok=True)
    SAVED.write_text(json.dumps(data))

    kite = KiteConnect(api_key=data["KITE_API_KEY"])
    print("\n1. Open this link in your browser and log in to Zerodha:\n\n   " + kite.login_url())
    print("\n2. After login the page may show an error. That is normal.")
    print("   Copy the FULL address from the browser's address bar and paste it here.\n")
    url = input("Address: ").strip()
    token = parse_qs(urlparse(url).query).get("request_token", [url])[0]
    try:
        session = kite.generate_session(token, api_secret=data["KITE_API_SECRET"])
    except Exception as e:  # noqa: BLE001
        print(f"\nLogin failed: {e}\nTry again; each address can be used only once.")
        return 1
    data["KITE_ACCESS_TOKEN"] = session["access_token"]
    data["KITE_TOKEN_DATE"] = date.today().isoformat()
    SAVED.write_text(json.dumps(data))
    print("\nSUCCESS: logged in for today. Now double-click 'Start Kite feed.cmd'.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
