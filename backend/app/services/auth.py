"""Registration, login and refresh-token rotation.

Refresh tokens are rotated on every use, within a `family` started at login.
Presenting a token that was already rotated or revoked means it leaked (or a
client raced itself): the WHOLE family is revoked and the user must log in
again. Clients must therefore never refresh concurrently.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.errors import ApiError
from app.core.security import (
    burn_password_check_async,
    create_access_token,
    hash_password_async,
    hash_refresh_token,
    needs_rehash,
    new_refresh_token,
    verify_password_async,
)
from app.models import RefreshToken, User
from app.models.enums import ActorType, KycStatus, UserRole, UserStatus
from app.services import mfa
from app.services.audit import audit


@dataclass(frozen=True, slots=True)
class TokenPair:
    access_token: str
    expires_in: int
    refresh_token: str
    refresh_expires_in: int


def normalize_email(email: str) -> str:
    return email.strip().lower()


async def get_user_by_email(s: AsyncSession, email: str) -> User | None:
    return await s.scalar(select(User).where(func.lower(User.email) == normalize_email(email)))


async def register(s: AsyncSession, *, email: str, password: str, full_name: str,
                   country: str | None, phone: str | None, ip: str | None) -> User:
    email = normalize_email(email)
    if await get_user_by_email(s, email) is not None:
        raise ApiError(409, "EMAIL_TAKEN", "an account with this email already exists")
    user = User(email=email, password_hash=await hash_password_async(password), full_name=full_name.strip(),
                country=country.upper() if country else None, phone=phone, role=UserRole.CLIENT,
                status=UserStatus.ACTIVE, kyc_status=KycStatus.NONE)
    s.add(user)
    try:
        await s.flush()
    except IntegrityError:  # concurrent registration with the same email
        raise ApiError(409, "EMAIL_TAKEN", "an account with this email already exists") from None
    await s.refresh(user)  # load server defaults (created_at) before the session closes
    audit(s, actor_type=ActorType.USER, actor_user_id=user.id, action="user.register",
          entity_type="user", entity_id=str(user.id), after={"email": email}, ip=ip)
    return user


async def _issue(s: AsyncSession, user: User, family_id: uuid.UUID, user_agent: str | None,
                 ip: str | None, now: datetime) -> tuple[TokenPair, RefreshToken]:
    st = get_settings()
    raw = new_refresh_token()
    row = RefreshToken(user_id=user.id, family_id=family_id, token_hash=hash_refresh_token(raw),
                       issued_at=now, expires_at=now + timedelta(seconds=st.jwt_refresh_ttl_seconds),
                       user_agent=(user_agent or "")[:512] or None, ip_address=ip)
    s.add(row)
    await s.flush()
    access, ttl = create_access_token(user.id, user.role.value, now)
    return TokenPair(access, ttl, raw, st.jwt_refresh_ttl_seconds), row


async def login(s: AsyncSession, *, email: str, password: str, user_agent: str | None,
                ip: str | None, code: str | None = None) -> TokenPair:
    user = await get_user_by_email(s, email)
    if user is None:
        await burn_password_check_async(password)
        raise ApiError(401, "INVALID_CREDENTIALS", "invalid email or password")
    if not await verify_password_async(user.password_hash, password):
        raise ApiError(401, "INVALID_CREDENTIALS", "invalid email or password")
    # only reveal the account state to someone who knows the password
    if user.status != UserStatus.ACTIVE:
        raise ApiError(403, "ACCOUNT_DISABLED", f"user is {user.status.value.lower()}")
    method = None
    if user.mfa_enabled:  # asked only of someone who knows the password
        user = await mfa.lock_user(s, user.id)
        if user.mfa_enabled:
            if not code or not code.strip():
                raise ApiError(401, "MFA_REQUIRED", "enter the code from your authenticator app")
            method = await mfa.check_code(s, user, code, ip=ip, status=401)
    if needs_rehash(user.password_hash):
        user.password_hash = await hash_password_async(password)
    now = datetime.now(UTC)
    user.last_login_at = now
    pair, _ = await _issue(s, user, uuid.uuid4(), user_agent, ip, now)
    audit(s, actor_type=ActorType.USER, actor_user_id=user.id, action="auth.login", entity_type="user",
          entity_id=str(user.id), after={"second_step": method} if method else None, ip=ip)
    return pair


async def _revoke_family(s: AsyncSession, family_id: uuid.UUID, now: datetime) -> None:
    await s.execute(update(RefreshToken)
                    .where(RefreshToken.family_id == family_id, RefreshToken.revoked_at.is_(None))
                    .values(revoked_at=now))


async def revoke_all_for_user(s: AsyncSession, user_id: uuid.UUID) -> None:
    await s.execute(update(RefreshToken)
                    .where(RefreshToken.user_id == user_id, RefreshToken.revoked_at.is_(None))
                    .values(revoked_at=datetime.now(UTC)))


async def refresh(s: AsyncSession, *, token: str, user_agent: str | None, ip: str | None) -> TokenPair:
    now = datetime.now(UTC)
    row = await s.scalar(select(RefreshToken).where(RefreshToken.token_hash == hash_refresh_token(token))
                         .with_for_update())
    if row is None:
        raise ApiError(401, "INVALID_REFRESH_TOKEN", "unknown refresh token")
    if row.revoked_at is not None:
        await _revoke_family(s, row.family_id, now)
        audit(s, actor_type=ActorType.SYSTEM, actor_user_id=row.user_id, action="auth.refresh_reuse",
              entity_type="user", entity_id=str(row.user_id), after={"family_id": row.family_id}, ip=ip)
        # the request fails, but the revocation must be COMMITTED
        raise ApiError(401, "REFRESH_TOKEN_REUSED", "session revoked; please log in again", commit=True)
    if row.expires_at <= now:
        raise ApiError(401, "INVALID_REFRESH_TOKEN", "refresh token expired")
    user = await s.get(User, row.user_id)
    if user is None or user.status != UserStatus.ACTIVE:
        await _revoke_family(s, row.family_id, now)
        raise ApiError(403, "ACCOUNT_DISABLED", "user is not active", commit=True)
    pair, new_row = await _issue(s, user, row.family_id, user_agent, ip, now)
    row.revoked_at = now
    row.replaced_by_id = new_row.id
    return pair


async def purge_refresh_tokens(s: AsyncSession, *, grace: timedelta = timedelta(days=1)) -> int:
    """Delete refresh-token rows past expiry (+ grace). Each refresh writes a row, so
    without this the table grows by ~100 rows per active session per day.

    Rotated/revoked rows are deliberately kept until they EXPIRE: they are what lets
    a replayed stolen token be recognised and its whole family revoked. After expiry
    a replay is refused anyway, so nothing is lost by deleting them.
    """
    res = await s.execute(delete(RefreshToken).where(RefreshToken.expires_at < datetime.now(UTC) - grace))
    return res.rowcount or 0


async def logout(s: AsyncSession, *, token: str) -> None:
    row = await s.scalar(select(RefreshToken).where(RefreshToken.token_hash == hash_refresh_token(token)))
    if row is not None:  # idempotent: unknown/expired tokens are fine
        await _revoke_family(s, row.family_id, datetime.now(UTC))
