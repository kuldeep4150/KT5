"""Confirmation codes: six digits, valid ten minutes, five tries, one per user.

A user made while confirmation is on is `email_pending` and cannot sign in until the code sent to
their address is entered together with their password. The password matters: registering again with
an unconfirmed address replaces the earlier details, so a code alone must never activate them."""

from __future__ import annotations

import hashlib
import hmac
import math
import secrets
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.errors import ApiError
from app.models import EmailCode, User
from app.models.enums import ActorType
from app.services.audit import audit

LIFETIME = timedelta(minutes=10)
COOLDOWN = timedelta(seconds=60)
MAX_ATTEMPTS = 5


def _hash(user_id: uuid.UUID, code: str) -> str:
    key = get_settings().jwt_secret.encode()
    return hmac.new(key, f"email-code:{user_id}:{code}".encode(), hashlib.sha256).hexdigest()


async def issue(s: AsyncSession, user_id: uuid.UUID) -> str:
    """Replace the user's code with a new one and return it, to be emailed after the commit."""
    now = datetime.now(UTC)
    row = await s.get(EmailCode, user_id, with_for_update=True)
    if row is not None and (wait := row.sent_at + COOLDOWN - now) > timedelta(0):
        seconds = math.ceil(wait.total_seconds())
        raise ApiError(429, "CODE_TOO_SOON", f"a code was just sent; wait {seconds} seconds",
                       headers={"Retry-After": str(seconds)})
    code = f"{secrets.randbelow(1_000_000):06d}"
    if row is None:
        row = EmailCode(user_id=user_id)
        s.add(row)
    row.code_hash, row.sent_at, row.expires_at, row.attempts = _hash(user_id, code), now, now + LIFETIME, 0
    await s.flush()
    return code


async def unsent(s: AsyncSession, user_id: uuid.UUID) -> None:
    """The email did not go out: don't make the user wait before asking again."""
    row = await s.get(EmailCode, user_id)
    if row is not None:
        row.sent_at = datetime.now(UTC) - COOLDOWN


def message(code: str) -> tuple[str, str]:
    return (f"{code} is your Pred X confirmation code",
            f"Your Pred X confirmation code is {code}\n\nIt works for 10 minutes. "
            "If you did not register, ignore this message: nothing happens without the code.")


async def confirm(s: AsyncSession, user: User, code: str, *, ip: str | None) -> None:
    row = await s.get(EmailCode, user.id, with_for_update=True)
    if row is None or row.expires_at <= datetime.now(UTC):
        raise ApiError(400, "CODE_EXPIRED", "this code has expired; ask for a new one")
    if row.attempts >= MAX_ATTEMPTS:
        raise ApiError(400, "CODE_EXPIRED", "too many wrong tries; ask for a new code")
    if not hmac.compare_digest(row.code_hash, _hash(user.id, code)):
        row.attempts += 1
        # the request fails, but the counted try must be COMMITTED
        raise ApiError(400, "CODE_INVALID", "that code is not right", commit=True)
    user.email_pending, user.email_verified_at = False, datetime.now(UTC)
    await s.delete(row)
    audit(s, actor_type=ActorType.USER, actor_user_id=user.id, action="user.email_confirmed",
          entity_type="user", entity_id=str(user.id), after={"email": user.email}, ip=ip)
