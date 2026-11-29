"""Passwords (Argon2id), access tokens (JWT, HS256) and refresh tokens (opaque).

* Access token: short-lived JWT; the API still loads the user on every request,
  so suspending a user takes effect immediately, not when the token expires.
* Refresh token: 256-bit random string. Only its SHA-256 is stored
  (refresh_tokens.token_hash). Rotated on every use; see services/auth.py.
"""

from __future__ import annotations

import asyncio
import hashlib
import secrets
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from functools import lru_cache

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

from app.core.config import get_settings

PASSWORD_MIN = 10
PASSWORD_MAX = 128  # Argon2 cost is per byte: cap input to bound CPU per login attempt

_ph = PasswordHasher()  # argon2id, library defaults (RFC 9106 low-memory profile)


# ------------------------------------------------------------------ passwords
def hash_password(password: str) -> str:
    return _ph.hash(password)


def verify_password(stored_hash: str, password: str) -> bool:
    try:
        return _ph.verify(stored_hash, password)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


def needs_rehash(stored_hash: str) -> bool:
    try:
        return _ph.check_needs_rehash(stored_hash)
    except InvalidHashError:
        return True


@lru_cache
def _dummy_hash() -> str:
    return _ph.hash(secrets.token_urlsafe(16))


def burn_password_check(password: str) -> None:
    """Spend the same time as a real check, so 'unknown email' and 'wrong
    password' can't be told apart by response time."""
    verify_password(_dummy_hash(), password)


# Argon2 is ~50-100 ms of CPU per call. Run on the event loop it would freeze
# everything else in the process (price fan-out, WebSockets) for that long per
# login. These run it in a small bounded pool instead (argon2-cffi releases the
# GIL), which also caps how much CPU a login flood can take: excess requests
# queue for a worker rather than for the event loop.
@lru_cache
def _hash_pool() -> ThreadPoolExecutor:
    return ThreadPoolExecutor(max_workers=get_settings().password_hash_workers,
                              thread_name_prefix="argon2")


async def _off_loop(fn, *args):  # type: ignore[no-untyped-def]
    return await asyncio.get_running_loop().run_in_executor(_hash_pool(), fn, *args)


async def hash_password_async(password: str) -> str:
    return await _off_loop(hash_password, password)


async def verify_password_async(stored_hash: str, password: str) -> bool:
    return await _off_loop(verify_password, stored_hash, password)


async def burn_password_check_async(password: str) -> None:
    await _off_loop(burn_password_check, password)


# ------------------------------------------------------------------ access tokens
class TokenError(Exception):
    pass


@dataclass(frozen=True, slots=True)
class AccessClaims:
    user_id: uuid.UUID
    role: str
    expires_at: datetime


def create_access_token(user_id: uuid.UUID, role: str, now: datetime | None = None) -> tuple[str, int]:
    st = get_settings()
    now = now or datetime.now(UTC)
    exp = now + timedelta(seconds=st.jwt_access_ttl_seconds)
    token = jwt.encode(
        {"sub": str(user_id), "role": role, "typ": "access", "iss": st.jwt_issuer,
         "iat": int(now.timestamp()), "exp": int(exp.timestamp()), "jti": secrets.token_hex(8)},
        st.jwt_secret, algorithm="HS256",
    )
    return token, st.jwt_access_ttl_seconds


def decode_access_token(token: str) -> AccessClaims:
    st = get_settings()
    try:
        c = jwt.decode(token, st.jwt_secret, algorithms=["HS256"], issuer=st.jwt_issuer,
                       options={"require": ["sub", "exp", "iat", "iss", "typ"]})
    except jwt.PyJWTError as exc:
        raise TokenError(str(exc)) from None
    if c.get("typ") != "access":
        raise TokenError("not an access token")
    try:
        user_id = uuid.UUID(c["sub"])
    except (ValueError, TypeError):
        raise TokenError("bad subject") from None
    return AccessClaims(user_id=user_id, role=str(c.get("role", "")),
                        expires_at=datetime.fromtimestamp(c["exp"], tz=UTC))


# ------------------------------------------------------------------ refresh tokens
def new_refresh_token() -> str:
    return "kt5r_" + secrets.token_urlsafe(32)


def hash_refresh_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()  # 64 hex chars = refresh_tokens.token_hash
