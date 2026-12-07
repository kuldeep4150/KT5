"""Back-office CRM: users and trading accounts (Phase I adds money and symbols).

Rules:
* staff (DEALER, RISK_MANAGER, ADMIN, SUPERADMIN) can read; ADMIN/SUPERADMIN can write
* nobody changes their own role or status (no self-escalation, no self-lockout)
* only a SUPERADMIN grants/revokes ADMIN or SUPERADMIN, or edits such a user
* suspending/closing a user revokes all their refresh tokens immediately
* every change is audited with before/after values, in the same transaction
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.api.accounts import account_out
from app.api.deps import STAFF_READ, STAFF_WRITE, client_ip, require_roles, sessionmaker_of, transaction
from app.api.scope import check_login, check_user, own_clients, scoped
from app.core.errors import ApiError
from app.core.security import hash_password_async
from app.models import AccountGroup, AuditLog, Order, Position, TradingAccount, User
from app.models.enums import AccountStatus, ActorType, OrderState, PositionStatus, UserRole, UserStatus
from app.schemas import (
    AdminAccountPatch,
    AdminSetPasswordIn,
    AdminUserDetail,
    AdminUserOut,
    AdminUserPatch,
    ClientIdCreated,
    ClientIdOut,
    CreateClientIdIn,
    Page,
    UserOut,
)
from app.services import client_ids
from app.services.accounts import accounts_for_user
from app.services.audit import audit
from app.services.auth import revoke_all_for_user

router = APIRouter(prefix="/api/v1/admin", tags=["admin"])

_PRIVILEGED = frozenset({UserRole.ADMIN, UserRole.SUPERADMIN})


def _user_fields(user: User) -> dict[str, object]:
    # Validate through UserOut (no `accounts` field): reading the ORM `User.accounts`
    # relationship here would trigger a lazy load, which can't run outside the session.
    return UserOut.model_validate(user).model_dump()


@router.get("/users", response_model=Page[AdminUserOut])
async def list_users(request: Request, q: str | None = Query(default=None, max_length=100),
                     status: UserStatus | None = None, limit: int = Query(default=50, ge=1, le=200),
                     offset: int = Query(default=0, ge=0),
                     actor: User = Depends(require_roles(*STAFF_READ))) -> Page[AdminUserOut]:
    n_accounts = (select(func.count()).select_from(TradingAccount)
                  .where(TradingAccount.user_id == User.id).scalar_subquery())
    referrer = aliased(User)
    child = aliased(User)
    n_referred = (select(func.count()).select_from(child)
                  .where(child.referred_by_id == User.id).scalar_subquery())
    owner = aliased(User)
    stmt = (select(User, n_accounts, referrer.email, referrer.full_name, referrer.referral_code, n_referred,
                   owner.email)
            .outerjoin(referrer, referrer.id == User.referred_by_id)
            .outerjoin(owner, owner.id == User.owner_admin_id))
    count = select(func.count()).select_from(User)
    if (mine := own_clients(actor)) is not None:
        stmt, count = stmt.where(mine), count.where(mine)
    if q:
        # treat the search text literally: escape LIKE wildcards
        escaped = q.replace("\\", "\\\\").replace("%", r"\%").replace("_", r"\_")
        like = f"%{escaped}%"
        cond = or_(User.email.ilike(like, escape="\\"), User.full_name.ilike(like, escape="\\"),
                   User.referral_code.ilike(like, escape="\\"))
        stmt, count = stmt.where(cond), count.where(cond)
    if status is not None:
        stmt, count = stmt.where(User.status == status), count.where(User.status == status)
    async with sessionmaker_of(request)() as s:
        total = await s.scalar(count) or 0
        rows = (await s.execute(stmt.order_by(User.created_at.desc()).limit(limit).offset(offset))).all()
    items = [AdminUserOut(**_user_fields(u), accounts=n, referred_by_email=re_, referred_by_name=rn,
                          referred_by_code=rc, referred_count=nr, owner_admin_id=u.owner_admin_id, owner_email=oe)
             for u, n, re_, rn, rc, nr, oe in rows]
    return Page[AdminUserOut](items=items, total=total, limit=limit, offset=offset)


async def _require_admin(s: AsyncSession, user_id: uuid.UUID) -> None:
    role = await s.scalar(select(User.role).where(User.id == user_id))
    if role != UserRole.ADMIN:
        raise ApiError(422, "NOT_AN_ADMIN", "choose a user whose role is ADMIN")


@router.get("/admins")
async def list_admins(request: Request, _: User = Depends(require_roles(UserRole.SUPERADMIN))) -> list[dict]:
    """The sub-brokers, each with their number of clients."""
    child = aliased(User)
    n = (select(func.count()).select_from(child).where(child.owner_admin_id == User.id).scalar_subquery())
    async with sessionmaker_of(request)() as s:
        rows = (await s.execute(select(User.id, User.email, User.full_name, n)
                                .where(User.role == UserRole.ADMIN).order_by(User.full_name))).all()
    return [{"id": str(i), "email": e, "name": name, "clients": c} for i, e, name, c in rows]


@router.get("/activity")
async def admin_activity(request: Request, admin_id: uuid.UUID | None = None,
                         limit: int = Query(default=200, ge=1, le=1000),
                         actor: User = Depends(require_roles(UserRole.ADMIN, UserRole.SUPERADMIN))) -> list[dict]:
    """What the sub-brokers did, newest first. A SUPERADMIN sees every admin (or one); an ADMIN only their own."""
    stmt = (select(AuditLog, User.email, User.full_name)
            .join(User, User.id == AuditLog.actor_user_id)
            .where(User.role == UserRole.ADMIN))
    if actor.role == UserRole.ADMIN:
        stmt = stmt.where(AuditLog.actor_user_id == actor.id)
    elif admin_id is not None:
        stmt = stmt.where(AuditLog.actor_user_id == admin_id)
    async with sessionmaker_of(request)() as s:
        rows = (await s.execute(stmt.order_by(AuditLog.id.desc()).limit(limit))).all()
    return [{"id": a.id, "at": a.created_at.isoformat(), "admin": email, "admin_name": name, "action": a.action,
             "entity_type": a.entity_type, "entity_id": a.entity_id, "before": a.before, "after": a.after,
             "ip": str(a.ip_address) if a.ip_address else None}
            for a, email, name in rows]


@router.post("/users/{user_id}/set-password", status_code=204)
async def set_user_password(user_id: uuid.UUID, body: AdminSetPasswordIn, request: Request,
                            actor: User = Depends(require_roles(*STAFF_WRITE))) -> None:
    """Staff choose a new password for a client, who is then signed out everywhere."""
    async with transaction(request) as s:
        user = await s.scalar(select(User).where(User.id == user_id).with_for_update())
        if user is None:
            raise ApiError(404, "USER_NOT_FOUND", "no such user")
        await check_user(s, actor, user_id)
        if user.id == actor.id:
            raise ApiError(403, "FORBIDDEN", "change your own password in your profile")
        if user.role in _PRIVILEGED and actor.role != UserRole.SUPERADMIN:
            raise ApiError(403, "FORBIDDEN", "only a SUPERADMIN can manage administrators")
        user.password_hash = await hash_password_async(body.password)
        if user.created_by_admin_id is not None and user.activated_at is None:
            user.activated_at, user.activation_hash, user.activation_expires_at = datetime.now(UTC), None, None
        user.mfa_failures, user.mfa_locked_until = 0, None
        await revoke_all_for_user(s, user.id)
        audit(s, actor_type=ActorType.ADMIN, actor_user_id=actor.id, action="user.set_password",
              entity_type="user", entity_id=str(user.id), ip=client_ip(request))


@router.get("/client-ids", response_model=list[ClientIdOut])
async def list_client_ids(request: Request,
                          actor: User = Depends(require_roles(*STAFF_READ))) -> list[ClientIdOut]:
    async with sessionmaker_of(request)() as s:
        return await client_ids.listing(s, actor=actor)


@router.post("/client-ids", response_model=ClientIdCreated, status_code=201)
async def create_client_id(body: CreateClientIdIn, request: Request,
                           actor: User = Depends(require_roles(*STAFF_WRITE))) -> ClientIdCreated:
    async with transaction(request) as s:
        if body.owner_admin_id is not None:
            if actor.role != UserRole.SUPERADMIN:
                raise ApiError(403, "FORBIDDEN", "only a SUPERADMIN can give an ID to another admin")
            await _require_admin(s, body.owner_admin_id)
        return await client_ids.create(s, admin=actor, full_name=body.full_name, phone=body.phone,
                                       email=body.email, ip=client_ip(request), owner_admin_id=body.owner_admin_id)


@router.post("/client-ids/{user_id}/new-code", response_model=ClientIdCreated)
async def new_activation_code(user_id: uuid.UUID, request: Request,
                              actor: User = Depends(require_roles(*STAFF_WRITE))) -> ClientIdCreated:
    async with transaction(request) as s:
        return await client_ids.new_code_for(s, admin=actor, user_id=user_id, ip=client_ip(request))


@router.get("/users/{user_id}", response_model=AdminUserDetail)
async def get_user(user_id: uuid.UUID, request: Request,
                   actor: User = Depends(require_roles(*STAFF_READ))) -> AdminUserDetail:
    async with sessionmaker_of(request)() as s:
        await check_user(s, actor, user_id)
        user = await s.get(User, user_id)
        if user is None:
            raise ApiError(404, "USER_NOT_FOUND", "no such user")
        accts = [account_out(a, g) for a, g in await accounts_for_user(s, user_id)]
    return AdminUserDetail(**_user_fields(user), accounts=accts)


@router.patch("/users/{user_id}", response_model=AdminUserOut)
async def patch_user(user_id: uuid.UUID, body: AdminUserPatch, request: Request,
                     actor: User = Depends(require_roles(*STAFF_WRITE))) -> AdminUserOut:
    changes = body.model_dump(exclude_unset=True)
    if not changes:
        raise ApiError(422, "NO_CHANGES", "nothing to update")
    async with transaction(request) as s:
        user = await s.scalar(select(User).where(User.id == user_id).with_for_update())
        if user is None:
            raise ApiError(404, "USER_NOT_FOUND", "no such user")
        await check_user(s, actor, user_id)
        if "owner_admin_id" in changes:
            if actor.role != UserRole.SUPERADMIN:
                raise ApiError(403, "FORBIDDEN", "only a SUPERADMIN can move a client to another admin")
            if changes["owner_admin_id"] is not None:
                await _require_admin(s, changes["owner_admin_id"])
        if scoped(actor) and "role" in changes:
            raise ApiError(403, "FORBIDDEN", "only a SUPERADMIN can change a user's role")
        if user.id == actor.id and ({"role", "status", "kyc_status"} & changes.keys()):
            raise ApiError(403, "FORBIDDEN", "you cannot change your own role, status or KYC")
        touches_privileged = user.role in _PRIVILEGED or changes.get("role") in _PRIVILEGED
        if touches_privileged and actor.role != UserRole.SUPERADMIN:
            raise ApiError(403, "FORBIDDEN", "only a SUPERADMIN can manage administrators")
        if "country" in changes and changes["country"]:
            changes["country"] = changes["country"].upper()

        before = {k: getattr(user, k) for k in changes}
        for k, v in changes.items():
            setattr(user, k, v)
        if changes.get("status") in (UserStatus.SUSPENDED, UserStatus.CLOSED):
            await revoke_all_for_user(s, user.id)
        audit(s, actor_type=ActorType.ADMIN, actor_user_id=actor.id, action="user.update",
              entity_type="user", entity_id=str(user.id), before=before, after=changes,
              ip=client_ip(request))
        await s.flush()
        await s.refresh(user)
        n = await s.scalar(select(func.count()).select_from(TradingAccount)
                           .where(TradingAccount.user_id == user.id))
        owner_email = await s.scalar(select(User.email).where(User.id == user.owner_admin_id))
        out = AdminUserOut(**_user_fields(user), accounts=n or 0, owner_admin_id=user.owner_admin_id,
                           owner_email=owner_email)
    return out


async def _require_empty(s: AsyncSession, acct: TradingAccount) -> None:
    """Only an account with no money, positions or pending orders can be closed. The caller
    holds the account lock, so none of these can appear before the commit."""
    held = await s.scalar(select(func.count()).select_from(Position).where(
        Position.account_login == acct.login, Position.status == PositionStatus.OPEN))
    pending = await s.scalar(select(func.count()).select_from(Order).where(
        Order.account_login == acct.login, Order.state == OrderState.PLACED))
    if held or pending or acct.balance != 0 or acct.credit != 0:
        raise ApiError(409, "ACCOUNT_NOT_EMPTY",
                       f"balance {acct.balance}, credit {acct.credit}, {held} open positions, {pending} pending "
                       "orders: all must be zero before closing")


@router.patch("/accounts/{login}")
async def patch_account(login: int, body: AdminAccountPatch, request: Request,
                        actor: User = Depends(require_roles(*STAFF_WRITE))) -> dict[str, object]:
    changes = body.model_dump(exclude_unset=True)
    if not changes:
        raise ApiError(422, "NO_CHANGES", "nothing to update")
    async with transaction(request) as s:
        acct = await s.scalar(select(TradingAccount).where(TradingAccount.login == login).with_for_update())
        if acct is None:
            raise ApiError(404, "ACCOUNT_NOT_FOUND", "no such account")
        await check_login(s, actor, login)
        if acct.user_id == actor.id:
            raise ApiError(403, "SELF_DEALING", "you cannot change your own account's settings")
        if any(changes[k] is None for k in changes if k != "commission_per_lot"):
            raise ApiError(422, "INVALID_VALUE", "only the commission can be cleared")
        group = await s.get(AccountGroup, acct.group_id)
        if "leverage" in changes and group is not None and changes["leverage"] > group.max_leverage:
            raise ApiError(422, "INVALID_LEVERAGE", f"leverage must be between 1 and {group.max_leverage}")
        if changes.get("status") == AccountStatus.CLOSED and acct.status != AccountStatus.CLOSED:
            await _require_empty(s, acct)
        before = {k: getattr(acct, k) for k in changes}
        for k, v in changes.items():
            setattr(acct, k, v)
        audit(s, actor_type=ActorType.ADMIN, actor_user_id=actor.id, action="account.update",
              entity_type="trading_account", entity_id=str(login), before=before, after=changes,
              ip=client_ip(request))
        await s.flush()
        await s.refresh(acct)
        out = account_out(acct, group.name if group else "").model_dump(mode="json")
    return out
