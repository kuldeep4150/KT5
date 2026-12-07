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
from app.services import mailer, mfa
from app.services.audit import audit
from app.services.wallet import ensure_wallet


@dataclass(frozen=True, slots=True)
class TokenPair:
    access_token: str
    expires_in: int
    refresh_token: str
    refresh_expires_in: int


def normalize_email(email: str) -> str:
    return email.strip().lower()


async def get_user_by_email(s: AsyncSession, email: str) -> User | None:
    """By email address, or by client ID when only digits are given (so both work to sign in)."""
    ident = normalize_email(email)
    if ident.isdigit():
        return await s.scalar(select(User).where(User.client_id == int(ident)))
    return await s.scalar(select(User).where(func.lower(User.email) == ident))


def _owner_of(referrer: User | None) -> uuid.UUID | None:
    """A client who joins with an ADMIN's code belongs to that admin; with a client's code, to that client's admin."""
    if referrer is None:
        return None
    return referrer.id if referrer.role == UserRole.ADMIN else referrer.owner_admin_id


async def register(s: AsyncSession, *, email: str, password: str, full_name: str,
                   country: str | None, phone: str | None, ip: str | None, confirm_email: bool = False,
                   referral_code: str | None = None) -> User:
    email = normalize_email(email)
    referrer = None
    if referral_code:
        referrer = await s.scalar(select(User).where(User.referral_code == referral_code.strip().upper()))
        if referrer is None:
            raise ApiError(400, "REFERRAL_INVALID", "this referral code does not exist: check it or leave it empty")
    existing = await get_user_by_email(s, email)
    if existing is not None:
        # never confirmed, so nobody has used it: the newest details win (and need the newest code)
        if not (confirm_email and existing.email_pending and existing.status == UserStatus.ACTIVE
                and existing.role == UserRole.CLIENT):
            raise ApiError(409, "EMAIL_TAKEN", "an account with this email already exists")
        existing.password_hash = await hash_password_async(password)
        existing.full_name, existing.phone = full_name.strip(), phone
        existing.country = country.upper() if country else None
        if referrer is not None and existing.referred_by_id is None and referrer.id != existing.id:
            existing.referred_by_id = referrer.id
            existing.owner_admin_id = existing.owner_admin_id or _owner_of(referrer)
        audit(s, actor_type=ActorType.USER, actor_user_id=existing.id, action="user.register_again",
              entity_type="user", entity_id=str(existing.id), after={"email": email}, ip=ip)
        await s.flush()
        await s.refresh(existing)
        return existing
    user = User(email=email, password_hash=await hash_password_async(password), full_name=full_name.strip(),
                country=country.upper() if country else None, phone=phone, role=UserRole.CLIENT,
                status=UserStatus.ACTIVE, kyc_status=KycStatus.NONE, email_pending=confirm_email,
                referred_by_id=referrer.id if referrer else None,
                owner_admin_id=_owner_of(referrer))
    s.add(user)
    try:
        await s.flush()
    except IntegrityError:  # concurrent registration with the same email
        raise ApiError(409, "EMAIL_TAKEN", "an account with this email already exists") from None
    await s.refresh(user)  # load server defaults (created_at) before the session closes
    await ensure_wallet(s, user.id)  # every user has a main wallet from the start
    audit(s, actor_type=ActorType.USER, actor_user_id=user.id, action="user.register",
          entity_type="user", entity_id=str(user.id),
          after={"email": email, "referred_by": str(referrer.id) if referrer else None}, ip=ip)
    return user


async def check_password(s: AsyncSession, *, email: str, password: str) -> User:
    """The user, only for someone who knows the password (and only while the user is active)."""
    user = await get_user_by_email(s, email)
    if user is None:
        await burn_password_check_async(password)
        raise ApiError(401, "INVALID_CREDENTIALS", "invalid email or password")
    if not await verify_password_async(user.password_hash, password):
        raise ApiError(401, "INVALID_CREDENTIALS", "invalid email or password")
    # only reveal the account state to someone who knows the password
    if user.status != UserStatus.ACTIVE:
        raise ApiError(403, "ACCOUNT_DISABLED", f"user is {user.status.value.lower()}")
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
    user = await check_password(s, email=email, password=password)
    if user.email_pending and await mailer.codes_required(s):
        raise ApiError(403, "EMAIL_NOT_VERIFIED", "confirm your email address to sign in")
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
