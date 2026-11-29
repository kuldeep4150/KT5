"""Bridge source admin.

    python -m app.gateway.cli create-source mt5-feed-1 [--cidr 10.0.0.5/32]
    python -m app.gateway.cli rotate-key mt5-feed-1
    python -m app.gateway.cli list

The API key is printed ONCE; only its hash is stored.
"""

from __future__ import annotations

import argparse
import asyncio

from sqlalchemy import select, update

from app.db.session import SessionLocal, engine
from app.gateway.auth import generate_api_key, hash_api_key
from app.models import BridgeSource
from app.models.enums import BridgeStatus


async def create_source(name: str, cidr: str | None) -> None:
    key = generate_api_key()
    async with SessionLocal() as s, s.begin():
        if await s.scalar(select(BridgeSource).where(BridgeSource.name == name)):
            raise SystemExit(f"source {name!r} already exists (use rotate-key)")
        s.add(BridgeSource(name=name, api_key_hash=hash_api_key(key), allowed_cidr=cidr,
                           status=BridgeStatus.DISCONNECTED))
    _print_key(name, key)


async def rotate_key(name: str) -> None:
    key = generate_api_key()
    async with SessionLocal() as s, s.begin():
        res = await s.execute(update(BridgeSource).where(BridgeSource.name == name)
                              .values(api_key_hash=hash_api_key(key)))
        if res.rowcount == 0:
            raise SystemExit(f"source {name!r} not found")
    _print_key(name, key)


async def list_sources() -> None:
    async with SessionLocal() as s:
        for src in (await s.scalars(select(BridgeSource).order_by(BridgeSource.id))).all():
            cidr = str(src.allowed_cidr) if src.allowed_cidr is not None else "any"  # asyncpg: IPv4Network
            print(f"{src.id:>3}  {src.name:<20} {src.status.value:<12} cidr={cidr:<18} "
                  f"last_tick={src.last_tick_at}  last_hb={src.last_heartbeat_at}")


def _print_key(name: str, key: str) -> None:
    print(f"source:  {name}\napi key: {key}\n\nSet InpSourceName/InpApiKey in KT5_PRICE_BRIDGE. "
          "This key is not stored and will not be shown again.")


def main() -> None:
    p = argparse.ArgumentParser(prog="python -m app.gateway.cli")
    sub = p.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("create-source")
    c.add_argument("name")
    c.add_argument("--cidr", default=None, help="only accept connections from this network")
    r = sub.add_parser("rotate-key")
    r.add_argument("name")
    sub.add_parser("list")
    args = p.parse_args()

    async def run() -> None:
        try:
            if args.cmd == "create-source":
                await create_source(args.name, args.cidr)
            elif args.cmd == "rotate-key":
                await rotate_key(args.name)
            else:
                await list_sources()
        finally:
            await engine.dispose()

    asyncio.run(run())


if __name__ == "__main__":
    main()
