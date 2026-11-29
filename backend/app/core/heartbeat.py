"""Liveness files for processes with no HTTP port.

A long-running loop calls `beat(name)`; the container health check runs
`python -m app.core.heartbeat <name> --max-age 30`. Without KT5_HEARTBEAT_DIR
(development, tests) `beat` does nothing.
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from pathlib import Path

ENV = "KT5_HEARTBEAT_DIR"


def beat(name: str) -> None:
    folder = os.environ.get(ENV)
    if not folder:
        return
    try:
        path = Path(folder) / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
    except OSError:  # a full or read-only disk must not stop trading
        pass


def age_s(name: str) -> float | None:
    """Seconds since the last beat, or None if there has never been one."""
    folder = os.environ.get(ENV)
    if not folder:
        return None
    try:
        return max(0.0, time.time() - (Path(folder) / name).stat().st_mtime)
    except OSError:
        return None


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m app.core.heartbeat")
    p.add_argument("name")
    p.add_argument("--max-age", type=float, default=30)
    args = p.parse_args(argv)
    age = age_s(args.name)
    if age is None or age > args.max_age:
        detail = f"no heartbeat (is {ENV} set?)" if age is None else f"last beat {age:.0f}s ago"
        print(f"{args.name}: {detail}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
