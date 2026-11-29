"""Two-step sign-in: authenticator-app codes (TOTP) with single-use recovery codes.

* Every function locks the user row, so a code can't be accepted twice by parallel requests.
* A TOTP code works once: the time step it belongs to must be newer than the last accepted one.
* MAX_FAILURES wrong codes lock the second step for LOCK. The counter lives in the database,
  so it holds even when Redis (the sign-in rate limiter) is down.
* Without KT5_MFA_KEY nothing can be set up and users who have it can't sign in (fail closed).
"""

from __future__ import annotations

import hashlib
import secrets
import time
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import totp
from app.core.config import get_settings
from app.core.errors import ApiError
from app.core.secretbox import SecretBoxError, open_secret, seal
from app.core.security import hash_refresh_token, verify_password_async
from app.models import RefreshToken, User
from app.models.enums import ActorType
from app.services.audit import audit

MAX_FAILURES = 5
LOCK = timedelta(minutes=15)
RECOVERY_CODES = 10
_RECOVERY_ALPHABET = "abcdefghjkmnpqrstuvwxyz23456789"  # no look-alikes


def _unavailable() -> ApiError:
    return ApiError(503, "MFA_UNAVAILABLE", "two-step sign-in is not available: contact support")


def _key() -> str:
    key = get_settings().mfa_encryption_key
    if key is None:
        raise _unavailable()
    return key


def _secret_of(user: User) -> str:
    try:
        return open_secret(user.mfa_secret_enc or "", _key())
    except SecretBoxError:
        raise _unavailable() from None


def _recovery_hash(code: str) -> str:
    normal = "".join(ch for ch in code.lower() if ch.isalnum())
    return hashlib.sha256(normal.encode()).hexdigest()


def _new_recovery_code() -> str:
    raw = "".join(secrets.choice(_RECOVERY_ALPHABET) for _ in range(10))  # ~49 bits, rate limited
    return f"{raw[:5]}-{raw[5:]}"


async def lock_user(s: AsyncSession, user_id: uuid.UUID) -> User:
    user = await s.scalar(select(User).where(User.id == user_id).with_for_update()
                          .execution_options(populate_existing=True))
    if user is None:
        raise ApiError(404, "NOT_FOUND", "user not found")
    return user


async def _require_password(user: User, password: str) -> None:
    if not await verify_password_async(user.password_hash, password):
        raise ApiError(403, "INVALID_PASSWORD", "that password is not correct")


async def check_code(s: AsyncSession, user: User, code: str, *, ip: str | None, status: int) -> str:
    """Accept an authenticator or recovery code for a LOCKED user row. Returns which kind.
    A failure raises an error that asks for the transaction to be committed, so it is counted."""
    now = datetime.now(UTC)
    if user.mfa_locked_until is not None and user.mfa_locked_until > now:
        wait = int((user.mfa_locked_until - now).total_seconds()) + 1
        raise ApiError(429, "MFA_LOCKED", "too many wrong codes; try again later",
                       headers={"Retry-After": str(wait)})
    secret = _secret_of(user)
    typed = code.strip().replace(" ", "")
    step = totp.matching_counter(secret, typed, time.time())
    method = None
    if step is not None and (user.mfa_last_counter is None or step > user.mfa_last_counter):
        user.mfa_last_counter, method = step, "totp"
    else:
        digest = _recovery_hash(code)
        remaining = list(user.mfa_recovery_hashes or [])
        if digest in remaining:
            remaining.remove(digest)
            user.mfa_recovery_hashes, method = remaining, "recovery"
    if method is None:
        user.mfa_failures += 1
        if user.mfa_failures >= MAX_FAILURES:
            user.mfa_failures, user.mfa_locked_until = 0, now + LOCK
        audit(s, actor_type=ActorType.USER, actor_user_id=user.id, action="auth.mfa_failed",
              entity_type="user", entity_id=str(user.id), ip=ip)
        raise ApiError(status, "MFA_INVALID", "that code is not correct", commit=True)
    user.mfa_failures, user.mfa_locked_until = 0, None
    if method == "recovery":
        audit(s, actor_type=ActorType.USER, actor_user_id=user.id, action="auth.mfa_recovery_used",
              entity_type="user", entity_id=str(user.id),
              after={"remaining": len(user.mfa_recovery_hashes or [])}, ip=ip)
    return method


async def setup(s: AsyncSession, *, user_id: uuid.UUID, password: str) -> tuple[str, str]:
    """Create a key to put into an authenticator app. Nothing is switched on yet."""
    user = await lock_user(s, user_id)
    await _require_password(user, password)
    if user.mfa_enabled_at is not None:
        raise ApiError(409, "MFA_ALREADY_ENABLED", "two-step sign-in is already on")
    secret = totp.new_secret()
    user.mfa_secret_enc = seal(secret, _key())
    return secret, totp.provisioning_uri(secret, user.email)


async def _revoke_sessions(s: AsyncSession, user_id: uuid.UUID, keep_token: str | None = None) -> None:
    q = update(RefreshToken).where(RefreshToken.user_id == user_id, RefreshToken.revoked_at.is_(None))
    if keep_token:
        family = await s.scalar(select(RefreshToken.family_id).where(
            RefreshToken.token_hash == hash_refresh_token(keep_token), RefreshToken.user_id == user_id))
        if family is not None:
            q = q.where(RefreshToken.family_id != family)
    await s.execute(q.values(revoked_at=datetime.now(UTC)))


async def enable(s: AsyncSession, *, user_id: uuid.UUID, code: str, keep_token: str | None,
                 ip: str | None) -> list[str]:
    """Switch it on once the app shows a correct code. Returns the recovery codes, ONCE."""
    user = await lock_user(s, user_id)
    if user.mfa_enabled_at is not None:
        raise ApiError(409, "MFA_ALREADY_ENABLED", "two-step sign-in is already on")
    if user.mfa_secret_enc is None:
        raise ApiError(409, "MFA_NOT_SET_UP", "start the setup first")
    step = totp.matching_counter(_secret_of(user), code.strip().replace(" ", ""), time.time())
    if step is None:
        raise ApiError(400, "MFA_INVALID", "that code is not correct")
    codes = [_new_recovery_code() for _ in range(RECOVERY_CODES)]
    user.mfa_enabled_at, user.mfa_last_counter = datetime.now(UTC), step
    user.mfa_recovery_hashes = [_recovery_hash(c) for c in codes]
    user.mfa_failures, user.mfa_locked_until = 0, None
    await _revoke_sessions(s, user.id, keep_token)  # sessions opened with the password alone end
    audit(s, actor_type=ActorType.USER, actor_user_id=user.id, action="auth.mfa_enabled",
          entity_type="user", entity_id=str(user.id), ip=ip)
    return codes


def _clear(user: User) -> None:
    user.mfa_secret_enc = user.mfa_enabled_at = user.mfa_last_counter = None
    user.mfa_recovery_hashes = user.mfa_locked_until = None
    user.mfa_failures = 0


async def disable(s: AsyncSession, *, user_id: uuid.UUID, password: str, code: str, ip: str | None) -> None:
    user = await lock_user(s, user_id)
    await _require_password(user, password)
    if user.mfa_enabled_at is None:
        raise ApiError(409, "MFA_NOT_ENABLED", "two-step sign-in is not on")
    await check_code(s, user, code, ip=ip, status=400)
    _clear(user)
    audit(s, actor_type=ActorType.USER, actor_user_id=user.id, action="auth.mfa_disabled",
          entity_type="user", entity_id=str(user.id), ip=ip)


async def reset(s: AsyncSession, *, email: str) -> None:
    """Operator action for a lost phone and lost recovery codes (command line only)."""
    from app.services.auth import get_user_by_email

    found = await get_user_by_email(s, email)
    if found is None:
        raise ApiError(404, "NOT_FOUND", "no user with that email")
    user = await lock_user(s, found.id)
    _clear(user)
    await _revoke_sessions(s, user.id)
    audit(s, actor_type=ActorType.SYSTEM, actor_user_id=None, action="auth.mfa_reset",
          entity_type="user", entity_id=str(user.id), after={"via": "cli"})
