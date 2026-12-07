"""IDs created in the back office: staff make the ID, the client sets the password.

The staff member gets a one-time activation code to pass to the client. Only its SHA-256 hash is kept.
The client opens "Activate ID", enters the ID, the code and a new password, then signs in with the ID.
An ID that has not been activated cannot sign in: it has a random password nobody knows.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import ApiError
from app.core.security import hash_password_async
from app.models import TradingAccount, User
from app.models.enums import ActorType, KycStatus, UserRole, UserStatus
from app.models.user import _CODE_LETTERS
from app.schemas import ClientIdCreated, ClientIdOut
from app.services.audit import audit
from app.services.wallet import ensure_wallet

CODE_VALID_DAYS = 14
NO_EMAIL = "@no-email.invalid"


def _new_code() -> str:
    return "".join(secrets.choice(_CODE_LETTERS) for _ in range(8))


def _hash(code: str) -> str:
    return hashlib.sha256(code.strip().upper().encode()).hexdigest()


def to_out(u: User, creator_email: str | None, accounts: int = 0) -> ClientIdOut:
    now = datetime.now(UTC)
    waiting = u.activated_at is None
    return ClientIdOut(
        user_id=u.id, client_id=u.client_id, full_name=u.full_name, phone=u.phone,
        email=None if u.email.endswith(NO_EMAIL) else u.email, created_at=u.created_at,
        created_by=creator_email, activated_at=u.activated_at, waiting=waiting,
        code_expired=waiting and u.activation_expires_at is not None and u.activation_expires_at < now,
        accounts=accounts)


async def create(s: AsyncSession, *, admin: User, full_name: str, phone: str | None, email: str | None,
                 ip: str | None, owner_admin_id: uuid.UUID | None = None) -> ClientIdCreated:
    client_id = int(await s.scalar(text("SELECT nextval('client_id_seq')")))
    address = (email or "").strip().lower() or f"id{client_id}{NO_EMAIL}"
    code = _new_code()
    user = User(email=address, password_hash=await hash_password_async(secrets.token_urlsafe(32)),
                full_name=full_name.strip(), phone=phone, role=UserRole.CLIENT, status=UserStatus.ACTIVE,
                kyc_status=KycStatus.NONE, email_pending=False, client_id=client_id,
                created_by_admin_id=admin.id, activation_hash=_hash(code),
                owner_admin_id=admin.id if admin.role == UserRole.ADMIN else owner_admin_id,
                activation_expires_at=datetime.now(UTC) + timedelta(days=CODE_VALID_DAYS))
    s.add(user)
    try:
        await s.flush()
    except IntegrityError:
        raise ApiError(409, "EMAIL_TAKEN", "an account with this email already exists") from None
    await s.refresh(user)
    await ensure_wallet(s, user.id)
    audit(s, actor_type=ActorType.ADMIN, actor_user_id=admin.id, action="user.create_id", entity_type="user",
          entity_id=str(user.id), after={"client_id": client_id, "name": full_name}, ip=ip)
    return ClientIdCreated(**to_out(user, admin.email).model_dump(), activation_code=code)


async def new_code_for(s: AsyncSession, *, admin: User, user_id: uuid.UUID, ip: str | None) -> ClientIdCreated:
    user = await s.scalar(select(User).where(User.id == user_id).with_for_update())
    if user is None or user.created_by_admin_id is None or (
            admin.role == UserRole.ADMIN and user.owner_admin_id != admin.id):
        raise ApiError(404, "ID_NOT_FOUND", "no such admin-created ID")
    if user.activated_at is not None:
        raise ApiError(409, "ALREADY_ACTIVATED", "the client already set a password for this ID")
    code = _new_code()
    user.activation_hash = _hash(code)
    user.activation_expires_at = datetime.now(UTC) + timedelta(days=CODE_VALID_DAYS)
    audit(s, actor_type=ActorType.ADMIN, actor_user_id=admin.id, action="user.new_activation_code",
          entity_type="user", entity_id=str(user.id), ip=ip)
    await s.flush()
    return ClientIdCreated(**to_out(user, admin.email).model_dump(), activation_code=code)


async def activate(s: AsyncSession, *, client_id: int, code: str, password: str, ip: str | None) -> None:
    bad = ApiError(400, "INVALID_ACTIVATION", "the ID or code is not correct, has expired, or was already used")
    user = await s.scalar(select(User).where(User.client_id == client_id).with_for_update())
    if (user is None or user.created_by_admin_id is None or user.activated_at is not None
            or not user.activation_hash or user.status != UserStatus.ACTIVE):
        await hash_password_async(code)  # similar time whether or not the ID exists
        raise bad
    expired = user.activation_expires_at is not None and user.activation_expires_at < datetime.now(UTC)
    if expired or not hmac.compare_digest(user.activation_hash, _hash(code)):
        raise bad
    user.password_hash = await hash_password_async(password)
    user.activation_hash, user.activation_expires_at = None, None
    user.activated_at = datetime.now(UTC)
    audit(s, actor_type=ActorType.USER, actor_user_id=user.id, action="user.activate_id", entity_type="user",
          entity_id=str(user.id), ip=ip)
    await s.flush()


async def listing(s: AsyncSession, *, actor: User, limit: int = 200) -> list[ClientIdOut]:
    creator = User.__table__.alias("c")
    n_accounts = (select(func.count()).select_from(TradingAccount)
                  .where(TradingAccount.user_id == User.id).scalar_subquery())
    rows = (await s.execute(
        select(User, creator.c.email, n_accounts)
        .outerjoin(creator, creator.c.id == User.created_by_admin_id)
        .where(User.created_by_admin_id.is_not(None), *([User.owner_admin_id == actor.id]
                                                        if actor.role == UserRole.ADMIN else []))
        .order_by(User.created_at.desc()).limit(limit))).all()
    return [to_out(u, c_email, n) for u, c_email, n in rows]
