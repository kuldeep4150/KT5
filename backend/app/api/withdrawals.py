"""USDT withdrawals (see models/withdrawal.py).

Rules:
* the client confirms with their password, and their two-step code if it is on
* money leaves only from the main wallet: what is on trading accounts must be transferred back first
* only ADMIN / SUPERADMIN staff mark a request paid or reject it, never one of their own
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

from fastapi import APIRouter, Depends, Query, Request, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import (
    GLOBAL_READ,
    GLOBAL_WRITE,
    client_ip,
    current_user,
    limiter_of,
    require_roles,
    sessionmaker_of,
    transaction,
)
from app.core.chains import normal_tx, valid_address
from app.core.errors import ApiError
from app.core.security import verify_password_async
from app.models import JournalEntry, User, Wallet, WithdrawalRequest
from app.models.enums import ActorType, CryptoNetwork, WithdrawalStatus
from app.services import ledger, mfa
from app.services import wallet as wallets_svc
from app.services.audit import audit

router = APIRouter(prefix="/api/v1", tags=["withdrawals"])
MINIMUM = Decimal("10")
MAX_PENDING = 3
PER_HOUR = 10


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class WithdrawalIn(_In):
    network: CryptoNetwork
    address: str = Field(min_length=34, max_length=64)
    amount: str = Field(pattern=r"^\d{1,9}(\.\d{1,2})?$")  # USDT, as a string: never a float
    request_id: str = Field(min_length=8, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")
    password: str = Field(min_length=1, max_length=128)
    code: str | None = Field(default=None, max_length=32)


class PaidIn(_In):
    tx_hash: str = Field(min_length=64, max_length=70)
    comment: str = Field(min_length=3, max_length=180)


class RefuseIn(_In):
    comment: str = Field(min_length=3, max_length=180)


def _row(w: WithdrawalRequest) -> dict:
    return {"id": w.id, "login": w.account_login, "network": w.network.value, "address": w.address,
            "amount": str(w.amount), "status": w.status.value, "tx_hash": w.tx_hash, "comment": w.comment,
            "created_at": w.created_at.isoformat(),
            "decided_at": None if w.decided_at is None else w.decided_at.isoformat()}


@router.get("/withdrawals")
async def my_withdrawals(request: Request, user: User = Depends(current_user)) -> list[dict]:
    async with sessionmaker_of(request)() as s:
        rows = (await s.scalars(select(WithdrawalRequest).where(WithdrawalRequest.user_id == user.id)
                                .order_by(WithdrawalRequest.id.desc()).limit(100))).all()
    return [_row(w) for w in rows]


@router.post("/withdrawals", status_code=status.HTTP_201_CREATED)
async def request_withdrawal(body: WithdrawalIn, request: Request, user: User = Depends(current_user)) -> dict:
    lim = limiter_of(request)
    if lim is not None and (wait := await lim.consume("withdraw", str(user.id), PER_HOUR, 3600)) is not None:
        raise ApiError(429, "TOO_MANY_REQUESTS", "too many withdrawal attempts; try again later",
                       headers={"Retry-After": str(wait)})
    if not valid_address(body.network, body.address):
        raise ApiError(422, "INVALID_ADDRESS",
                       f"that is not a {body.network.value} wallet address: copy it again from your wallet")
    amount = Decimal(body.amount)
    if amount < MINIMUM:
        raise ApiError(422, "BELOW_MINIMUM", f"the minimum withdrawal is {MINIMUM} USDT")
    if not await verify_password_async(user.password_hash, body.password):
        raise ApiError(403, "INVALID_PASSWORD", "that password is not correct")

    async def earlier(s: AsyncSession) -> WithdrawalRequest | None:
        return await s.scalar(select(WithdrawalRequest).where(
            WithdrawalRequest.user_id == user.id, WithdrawalRequest.request_id == body.request_id))

    async with transaction(request) as s:
        me = await mfa.lock_user(s, user.id)  # one request at a time per client
        done = await earlier(s)
        if done is not None:  # a retry: the same answer, nothing taken twice
            if (done.network, done.address, done.amount) != (body.network, body.address, amount):
                raise ApiError(409, "REQUEST_ID_REUSED", "this request id was used for a different withdrawal")
            return _row(done)
        if me.mfa_enabled:
            if not body.code:
                raise ApiError(403, "MFA_REQUIRED", "enter the code from your authenticator app")
            await mfa.check_code(s, me, body.code, ip=client_ip(request), status=403)
        waiting = await s.scalar(select(func.count()).select_from(WithdrawalRequest).where(
            WithdrawalRequest.user_id == user.id, WithdrawalRequest.status == WithdrawalStatus.PENDING))
        if waiting >= MAX_PENDING:
            raise ApiError(409, "TOO_MANY_PENDING", f"{MAX_PENDING} withdrawals are already waiting")
        w = WithdrawalRequest(user_id=user.id, request_id=body.request_id, network=body.network,
                              address=body.address, amount=amount, status=WithdrawalStatus.PENDING)
        s.add(w)
        await s.flush()
        booked = await wallets_svc.withdraw(
            s, user_id=user.id, amount_usd=amount, idempotency_key=f"usdtw:{w.id}",
            reference=("USDT_WITHDRAWAL", str(w.id)),
            description=f"USDT {body.network.value} withdrawal #{w.id}")
        w.entry_id = booked.id
        await s.flush()
        await s.refresh(w)
        audit(s, actor_type=ActorType.USER, actor_user_id=user.id, action="withdrawal.requested",
              entity_type="withdrawal_request", entity_id=str(w.id),
              after={"network": body.network, "address": body.address, "amount": amount, "entry": booked.id},
              ip=client_ip(request))
        out = _row(w)
    return out


@router.get("/admin/withdrawals")
async def admin_withdrawals(request: Request, state: WithdrawalStatus = WithdrawalStatus.PENDING,
                            limit: int = Query(default=100, ge=1, le=500),
                            actor: User = Depends(require_roles(*GLOBAL_READ))) -> list[dict]:
    """Waiting ones oldest first; decided ones newest first."""
    order = WithdrawalRequest.id.asc() if state == WithdrawalStatus.PENDING else WithdrawalRequest.id.desc()
    async with sessionmaker_of(request)() as s:
        rows = (await s.execute(
            select(WithdrawalRequest, User.email, User.full_name, Wallet.number)
            .join(User, User.id == WithdrawalRequest.user_id)
            .outerjoin(Wallet, Wallet.user_id == WithdrawalRequest.user_id)
            .where(WithdrawalRequest.status == state).order_by(order).limit(limit))).all()
    return [{**_row(w), "email": email, "name": name, "wallet": number, "own": w.user_id == actor.id}
            for w, email, name, number in rows]


async def _pending(s: AsyncSession, withdrawal_id: int, actor: User) -> WithdrawalRequest:
    w = await s.scalar(select(WithdrawalRequest).where(WithdrawalRequest.id == withdrawal_id).with_for_update())
    if w is None:
        raise ApiError(404, "WITHDRAWAL_NOT_FOUND", "no such withdrawal")
    if w.user_id == actor.id:
        raise ApiError(403, "SELF_DEALING", "you cannot operate on your own withdrawal")
    if w.status != WithdrawalStatus.PENDING:
        raise ApiError(409, "ALREADY_DECIDED", f"this withdrawal is already {w.status.value.lower()}")
    return w


@router.post("/admin/withdrawals/{withdrawal_id}/paid")
async def paid(withdrawal_id: int, body: PaidIn, request: Request,
               actor: User = Depends(require_roles(*GLOBAL_WRITE))) -> dict:
    """Record that it has been paid from the company's wallet. The account was debited already."""
    try:
        async with transaction(request) as s:
            w = await _pending(s, withdrawal_id, actor)
            tx = normal_tx(w.network, body.tx_hash)
            if tx is None:
                raise ApiError(422, "INVALID_TRANSACTION_ID", f"that is not a {w.network.value} transaction ID")
            if await s.scalar(select(JournalEntry.id).where(JournalEntry.reverses_entry_id == w.entry_id)):
                raise ApiError(409, "DEBIT_REVERSED", "the money went back to the account: do not pay this request")
            w.status, w.tx_hash, w.comment = WithdrawalStatus.PAID, tx, body.comment
            w.decided_at, w.decided_by = datetime.now(UTC), actor.id
            await s.flush()
            audit(s, actor_type=ActorType.ADMIN, actor_user_id=actor.id, action="withdrawal.paid",
                  entity_type="withdrawal_request", entity_id=str(w.id),
                  after={"amount": w.amount, "address": w.address, "tx": tx, "comment": body.comment},
                  ip=client_ip(request))
            out = _row(w)
    except IntegrityError:
        raise ApiError(409, "TRANSACTION_ALREADY_USED", "that transaction ID settles another withdrawal") from None
    return out


@router.post("/admin/withdrawals/{withdrawal_id}/reject")
async def refuse(withdrawal_id: int, body: RefuseIn, request: Request,
                 actor: User = Depends(require_roles(*GLOBAL_WRITE))) -> dict:
    """Reject, and put the amount back where it was taken from."""
    async with transaction(request) as s:
        w = await _pending(s, withdrawal_id, actor)
        reason = f"withdrawal #{w.id} rejected"
        if w.account_login is None:
            back_id = (await wallets_svc.refund(s, user_id=w.user_id, entry_id=w.entry_id, created_by=actor.id,
                                                reason=reason)).id
        else:  # made before wallets: it was taken from a trading account
            back_id = (await ledger.reverse(s, entry_id=w.entry_id, created_by=actor.id, reason=reason)).entry_id
        w.status, w.comment, w.refund_entry_id = WithdrawalStatus.REJECTED, body.comment, back_id
        w.decided_at, w.decided_by = datetime.now(UTC), actor.id
        await s.flush()
        audit(s, actor_type=ActorType.ADMIN, actor_user_id=actor.id, action="withdrawal.rejected",
              entity_type="withdrawal_request", entity_id=str(w.id),
              after={"amount": w.amount, "comment": body.comment, "entry": back_id}, ip=client_ip(request))
        out = _row(w)
    return out
