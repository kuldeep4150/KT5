"""Operator CLI.

    python -m app.cli create-admin admin@example.com --name "Ops Admin"
    python -m app.cli purge-tokens          # delete expired refresh tokens (schedule daily)
    python -m app.cli reset-mfa a@b.com     # lost phone: switch two-step sign-in off, end sessions

Creates (or promotes) a SUPERADMIN. The password is read from the terminal,
never from arguments or the environment, so it doesn't end up in shell history.
"""

from __future__ import annotations

import argparse
import asyncio
import getpass

from app.core.security import PASSWORD_MAX, PASSWORD_MIN, hash_password
from app.db.session import SessionLocal, engine
from app.models.enums import ActorType, KycStatus, UserRole, UserStatus
from app.services import mfa
from app.services.audit import audit
from app.services.auth import get_user_by_email, normalize_email, purge_refresh_tokens


def _read_password() -> str:
    while True:
        pw = getpass.getpass("Password: ")
        if not PASSWORD_MIN <= len(pw) <= PASSWORD_MAX:
            print(f"Password must be {PASSWORD_MIN}-{PASSWORD_MAX} characters.")
            continue
        if getpass.getpass("Repeat password: ") != pw:
            print("Passwords do not match.")
            continue
        return pw


async def create_admin(email: str, name: str) -> None:
    from app.models import User

    email = normalize_email(email)
    async with SessionLocal() as s, s.begin():
        user = await get_user_by_email(s, email)
        if user is not None:
            before = {"role": user.role, "status": user.status}
            user.role, user.status = UserRole.SUPERADMIN, UserStatus.ACTIVE
            action = "user.promote_superadmin"
        else:
            user = User(email=email, password_hash=hash_password(_read_password()), full_name=name,
                        role=UserRole.SUPERADMIN, status=UserStatus.ACTIVE, kyc_status=KycStatus.NONE)
            s.add(user)
            before = None
            action = "user.create_superadmin"
        await s.flush()
        audit(s, actor_type=ActorType.SYSTEM, actor_user_id=None, action=action, entity_type="user",
              entity_id=str(user.id), before=before, after={"role": UserRole.SUPERADMIN, "via": "cli"})
    print(f"{email} is a SUPERADMIN ({'promoted' if before else 'created'}).")


async def reset_mfa(email: str) -> None:
    async with SessionLocal() as s, s.begin():
        await mfa.reset(s, email=email)
    print(f"two-step sign-in is off for {normalize_email(email)}; their sessions were ended")


async def purge_tokens() -> None:
    async with SessionLocal() as s, s.begin():
        n = await purge_refresh_tokens(s)
    print(f"deleted {n} expired refresh tokens")


def main() -> None:
    p = argparse.ArgumentParser(prog="python -m app.cli")
    sub = p.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("create-admin", help="create or promote a SUPERADMIN")
    c.add_argument("email")
    c.add_argument("--name", default="Administrator")
    sub.add_parser("purge-tokens", help="delete refresh tokens past expiry")
    r = sub.add_parser("reset-mfa", help="switch a user's two-step sign-in off (verify who is asking first)")
    r.add_argument("email")
    args = p.parse_args()

    async def run() -> None:
        try:
            if args.cmd == "purge-tokens":
                await purge_tokens()
            elif args.cmd == "reset-mfa":
                await reset_mfa(args.email)
            else:
                await create_admin(args.email, args.name)
        finally:
            await engine.dispose()

    asyncio.run(run())


if __name__ == "__main__":
    main()
