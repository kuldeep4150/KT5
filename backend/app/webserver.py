"""Runs the website and API on one machine (the Windows server), behind Caddy.

    python -m app.webserver

Same settings as the other programs (infra/gateway.env). Only Caddy, on this machine, may reach
it: it listens on 127.0.0.1 and the client address comes from Caddy's X-Forwarded-For
(KT5_TRUSTED_PROXY_HOPS=1).
"""

from __future__ import annotations

import os

import uvicorn


def main() -> None:
    uvicorn.run("app.main:app", host="127.0.0.1", port=int(os.environ.get("KT5_WEB_PORT", "8000")),
                ws_max_size=65536, proxy_headers=False, log_level="info")


if __name__ == "__main__":
    main()
