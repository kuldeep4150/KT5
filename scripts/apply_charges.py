"""Sets KT5's trading charges in the database named by KT5_DATABASE_URL, or in the hosted one.

    python scripts/apply_charges.py            hosted database (infra/owner.env, restricted role)
    python scripts/apply_charges.py --local    whatever KT5_DATABASE_URL says

Forex and metals: commission 5 per standard lot when a position opens (5 USD per lot on Standard
accounts, 5 USC per cent lot on Cent accounts), and a swap of 15 per standard lot every night,
Buy and Sell. Other symbols: neither. All of it can be changed in the back office afterwards.
"""

from __future__ import annotations

import asyncio
import os
import sys
from decimal import Decimal

from setup_database import ROOT

sys.path.insert(0, str(ROOT / "backend"))
COMMISSION = Decimal("5")
SWAP = Decimal("-15")  # negative: the client pays
CHARGED = ("FOREX", "METAL")


async def apply() -> None:
    from sqlalchemy import select

    from app.db.session import SessionLocal, engine
    from app.models import AccountGroup, GroupSymbol, Instrument
    from app.models.enums import ActorType, SwapMode
    from app.services.audit import audit

    try:
        async with SessionLocal() as s, s.begin():
            def log(action: str, kind: str, key: str, before: dict, after: dict) -> None:
                audit(s, actor_type=ActorType.SYSTEM, actor_user_id=None, action=action, entity_type=kind,
                      entity_id=key, before=before, after={**after, "via": "scripts/apply_charges.py"})

            groups = (await s.scalars(select(AccountGroup))).all()
            instruments = (await s.scalars(select(Instrument).order_by(Instrument.sort_order))).all()
            for g in groups:
                if g.commission_per_lot != COMMISSION:
                    log("group.update", "account_group", g.name, {"commission_per_lot": g.commission_per_lot},
                        {"commission_per_lot": COMMISSION})
                    g.commission_per_lot = COMMISSION
                print(f"{g.name}: commission {COMMISSION} per lot")
            for i in instruments:
                charged = i.asset_class.value in CHARGED
                mode, rate, triple = (SwapMode.MONEY_PER_LOT, SWAP, 0) if charged else (SwapMode.DISABLED, 0, 3)
                before = {"swap_mode": i.swap_mode, "swap_long": i.swap_long, "swap_short": i.swap_short,
                          "triple_swap_day": i.triple_swap_day}
                i.swap_mode, i.swap_long, i.swap_short, i.triple_swap_day = mode, Decimal(rate), Decimal(rate), triple
                log("instrument.update", "instrument", i.symbol, before,
                    {"swap_mode": mode, "swap_long": rate, "swap_short": rate, "triple_swap_day": triple})
                for g in groups:
                    row = await s.get(GroupSymbol, (g.id, i.id))
                    if row is None:
                        if charged:
                            continue
                        row = GroupSymbol(group_id=g.id, instrument_id=i.id, enabled=True)
                        s.add(row)
                    # a symbol's own swap setting would hide the new one
                    row.swap_long = row.swap_short = None
                    row.commission_per_lot = None if charged else Decimal(0)
                    log("group_symbol.update", "group_symbol", f"{g.name}/{i.symbol}", {},
                        {"commission_per_lot": row.commission_per_lot})
                print(f"{i.symbol}: " + ("commission and swap" if charged else "no commission, no swap"))
    finally:
        await engine.dispose()


def main(argv: list[str]) -> int:
    if "--local" not in argv:
        from render_database_url import build

        os.environ["KT5_DATABASE_URL"] = build()
        os.environ["KT5_ENV"] = "dev"  # only the database is used
    asyncio.run(apply())
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
