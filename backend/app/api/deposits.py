"""USDT deposits (see models/deposit.py).

Rules:
* only a SUPERADMIN with two-step sign-in changes a wallet address, confirming with a fresh code
* nothing is credited until ADMIN / SUPERADMIN staff approve it, never on an account of their own
* one transaction ID is credited at most once; every change and decision is in the audit log
"""

from __future__ import annotations

import base64
import binascii
import hashlib
from datetime import UTC, datetime
from decimal import Decimal

from fastapi import APIRouter, Depends, Query, Request, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.accounts import _owned
from app.api.admin_ops import _foreign_account, _refuse_if_closed
from app.api.deps import (
    STAFF_READ,
    STAFF_WRITE,
    client_ip,
    current_user,
    limiter_of,
    require_roles,
    sessionmaker_of,
    transaction,
)
from app.core.chains import normal_tx, valid_address
from app.core.errors import ApiError
from app.models import DepositRequest, DepositWallet, TradingAccount, User
from app.models.enums import AccountStatus, ActorType, CryptoNetwork, DepositStatus, UserRole
from app.services import ledger, mfa
from app.services.audit import audit

router = APIRouter(prefix="/api/v1", tags=["deposits"])
MAX_PENDING = 5
PER_HOUR = 20
_AMOUNT = r"^\d{1,9}(\.\d{1,2})?$"  # a string: never a float
QR_LIMIT = 56_000  # characters of the data URL: a request body may not exceed 64 KB
_PICTURES = {"data:image/png;base64,": b"\x89PNG\r\n\x1a\n", "data:image/jpeg;base64,": b"\xff\xd8\xff"}


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class DepositIn(_In):
    network: CryptoNetwork
    amount: str = Field(pattern=_AMOUNT)
    tx_hash: str = Field(min_length=64, max_length=70)
    address: str = Field(min_length=34, max_length=64)  # the address that was on screen


class WalletIn(_In):
    address: str = Field(min_length=34, max_length=64)
    min_amount: str = Field(pattern=_AMOUNT)
    active: bool = True
    # omitted: keep the picture (unless the address changes); "": remove it
    qr: str | None = Field(default=None, max_length=QR_LIMIT)
    code: str = Field(min_length=6, max_length=32)  # a fresh two-step sign-in code


class ApproveIn(_In):
    amount: str = Field(pattern=_AMOUNT)  # what really arrived, as checked on the blockchain
    comment: str = Field(min_length=3, max_length=180)


class RejectIn(_In):
    comment: str = Field(min_length=3, max_length=180)


def _row(d: DepositRequest) -> dict:
    return {"id": d.id, "login": d.account_login, "network": d.network.value, "address": d.address,
            "tx_hash": d.tx_hash, "amount": str(d.amount_claimed), "status": d.status.value,
            "credited": None if d.amount_credited is None else str(d.amount_credited), "comment": d.comment,
            "created_at": d.created_at.isoformat(),
            "decided_at": None if d.decided_at is None else d.decided_at.isoformat()}


def _is_picture(url: str) -> bool:
    """Only a real PNG or JPEG: the value is put into an <img> on every client's screen."""
    for prefix, magic in _PICTURES.items():
        if url.startswith(prefix):
            try:
                return base64.b64decode(url[len(prefix):], validate=True).startswith(magic)
            except (binascii.Error, ValueError):
                return False
    return False


def _fingerprint(url: str | None) -> str | None:
    return None if url is None else hashlib.sha256(url.encode()).hexdigest()


def _wallet(w: DepositWallet) -> dict:
    return {"network": w.network.value, "address": w.address, "qr": w.qr_image, "min_amount": str(w.min_amount),
            "active": w.is_active,
            "updated_at": w.updated_at.isoformat()}


# ------------------------------------------------------------------ client
@router.get("/deposits/wallets")
async def wallets(request: Request, _: User = Depends(current_user)) -> list[dict]:
    """Where to send USDT: the networks that are switched on."""
    async with sessionmaker_of(request)() as s:
        rows = (await s.scalars(select(DepositWallet).where(DepositWallet.is_active.is_(True))
                                .order_by(DepositWallet.network))).all()
    return [{"network": w.network.value, "address": w.address, "qr": w.qr_image, "min_amount": str(w.min_amount)}
            for w in rows]


@router.get("/deposits")
async def my_deposits(request: Request, user: User = Depends(current_user)) -> list[dict]:
    async with sessionmaker_of(request)() as s:
        rows = (await s.scalars(select(DepositRequest).where(DepositRequest.user_id == user.id)
                                .order_by(DepositRequest.id.desc()).limit(100))).all()
    return [_row(d) for d in rows]


@router.post("/accounts/{login}/deposits", status_code=status.HTTP_201_CREATED)
async def report_deposit(login: int, body: DepositIn, request: Request, user: User = Depends(current_user)) -> dict:
    """The client says: I have sent this. It waits for a person to check it; no money moves here."""
    lim = limiter_of(request)
    if lim is not None and (wait := await lim.consume("deposit", str(user.id), PER_HOUR, 3600)) is not None:
        raise ApiError(429, "TOO_MANY_REQUESTS", "too many deposit reports; try again later",
                       headers={"Retry-After": str(wait)})
    tx = normal_tx(body.network, body.tx_hash)
    if tx is None:
        shape = "64 letters and numbers" if body.network == CryptoNetwork.TRC20 else "0x and 64 letters and numbers"
        raise ApiError(422, "INVALID_TRANSACTION_ID", f"a {body.network.value} transaction ID is {shape}")
    if not valid_address(body.network, body.address):
        raise ApiError(422, "INVALID_ADDRESS", "that is not a wallet address on this network")
    amount = Decimal(body.amount)
    try:
        async with transaction(request) as s:
            account, _ = await _owned(s, login, user)
            if account.status != AccountStatus.ACTIVE:
                raise ApiError(409, "ACCOUNT_NOT_ACTIVE", "this account cannot receive deposits")
            wallet = await s.get(DepositWallet, body.network)
            if wallet is None or not wallet.is_active:
                raise ApiError(409, "NETWORK_UNAVAILABLE", f"{body.network.value} deposits are not open")
            if amount < wallet.min_amount:
                raise ApiError(422, "BELOW_MINIMUM", f"the minimum is {wallet.min_amount} USDT")
            await s.execute(select(User.id).where(User.id == user.id).with_for_update())  # holds the limit
            waiting = await s.scalar(select(func.count()).select_from(DepositRequest).where(
                DepositRequest.user_id == user.id, DepositRequest.status == DepositStatus.PENDING))
            if waiting >= MAX_PENDING:
                raise ApiError(409, "TOO_MANY_PENDING", f"{MAX_PENDING} deposits are already waiting to be checked")
            d = DepositRequest(user_id=user.id, account_login=login, network=body.network, address=body.address,
                               tx_hash=tx, amount_claimed=amount, status=DepositStatus.PENDING)
            s.add(d)
            await s.flush()
            await s.refresh(d)
            audit(s, actor_type=ActorType.USER, actor_user_id=user.id, action="deposit.reported",
                  entity_type="deposit_request", entity_id=str(d.id),
                  after={"login": login, "network": body.network, "amount": amount, "tx": tx}, ip=client_ip(request))
            out = _row(d)
    except IntegrityError:
        raise ApiError(409, "ALREADY_REPORTED", "this transaction ID has already been reported") from None
    return out


# ------------------------------------------------------------------ back office
@router.get("/admin/wallets")
async def admin_wallets(request: Request, _: User = Depends(require_roles(*STAFF_READ))) -> list[dict]:
    async with sessionmaker_of(request)() as s:
        rows = (await s.scalars(select(DepositWallet).order_by(DepositWallet.network))).all()
    return [_wallet(w) for w in rows]


@router.put("/admin/wallets/{network}")
async def set_wallet(network: CryptoNetwork, body: WalletIn, request: Request,
                     actor: User = Depends(require_roles(UserRole.SUPERADMIN))) -> dict:
    if not actor.mfa_enabled:
        raise ApiError(403, "TWO_STEP_REQUIRED",
                       "switch on two-step sign-in for your account before changing wallet addresses")
    if not valid_address(network, body.address):
        raise ApiError(422, "INVALID_ADDRESS",
                       f"that is not a {network.value} address: copy it again from your wallet")
    if body.qr and not _is_picture(body.qr):
        raise ApiError(422, "INVALID_PICTURE", "the QR code must be a PNG or JPG picture")
    minimum = Decimal(body.min_amount)
    if minimum <= 0:
        raise ApiError(422, "INVALID_AMOUNT", "the minimum must be above 0")
    lim = limiter_of(request)
    if lim is not None and (wait := await lim.consume("wallet", str(actor.id), PER_HOUR, 3600)) is not None:
        raise ApiError(429, "TOO_MANY_REQUESTS", "too many attempts; try again later",
                       headers={"Retry-After": str(wait)})
    async with transaction(request) as s:
        me = await mfa.lock_user(s, actor.id)
        await mfa.check_code(s, me, body.code, ip=client_ip(request), status=403)
        w = await s.get(DepositWallet, network)
        before = None if w is None else {"address": w.address, "min_amount": w.min_amount, "active": w.is_active,
                                         "qr_sha256": _fingerprint(w.qr_image)}
        if w is None:
            w = DepositWallet(network=network)
            s.add(w)
        # a picture belongs to one address: never leave an old one beside a new address
        qr = w.qr_image if body.qr is None and w.address == body.address else body.qr or None
        w.address, w.qr_image, w.min_amount, w.is_active = body.address, qr, minimum, body.active
        w.updated_by, w.updated_at = actor.id, datetime.now(UTC)
        await s.flush()
        audit(s, actor_type=ActorType.ADMIN, actor_user_id=actor.id, action="wallet.set",
              entity_type="deposit_wallet", entity_id=network.value, before=before,
              after={"address": body.address, "min_amount": minimum, "active": body.active,
                     "qr_sha256": _fingerprint(qr)}, ip=client_ip(request))
        out = _wallet(w)
    return out


@router.get("/admin/deposits")
async def admin_deposits(request: Request, state: DepositStatus = DepositStatus.PENDING,
                         limit: int = Query(default=100, ge=1, le=500),
                         actor: User = Depends(require_roles(*STAFF_READ))) -> list[dict]:
    """Waiting ones oldest first; decided ones newest first."""
    order = DepositRequest.id.asc() if state == DepositStatus.PENDING else DepositRequest.id.desc()
    async with sessionmaker_of(request)() as s:
        rows = (await s.execute(
            select(DepositRequest, User.email, User.full_name, TradingAccount.currency, DepositWallet.address)
            .join(User, User.id == DepositRequest.user_id)
            .join(TradingAccount, TradingAccount.login == DepositRequest.account_login)
            .outerjoin(DepositWallet, DepositWallet.network == DepositRequest.network)
            .where(DepositRequest.status == state).order_by(order).limit(limit))).all()
    return [{**_row(d), "email": email, "name": name, "currency": currency.value,
             "address_is_current": d.address == current, "own": d.user_id == actor.id}
            for d, email, name, currency, current in rows]


async def _pending(s: AsyncSession, deposit_id: int, actor: User) -> DepositRequest:
    d = await s.scalar(select(DepositRequest).where(DepositRequest.id == deposit_id).with_for_update())
    if d is None:
        raise ApiError(404, "DEPOSIT_NOT_FOUND", "no such deposit")
    await _foreign_account(s, d.account_login, actor)
    if d.status != DepositStatus.PENDING:
        raise ApiError(409, "ALREADY_DECIDED", f"this deposit is already {d.status.value.lower()}")
    return d


@router.post("/admin/deposits/{deposit_id}/approve")
async def approve(deposit_id: int, body: ApproveIn, request: Request,
                  actor: User = Depends(require_roles(*STAFF_WRITE))) -> dict:
    """Credit the account with the amount that really arrived (1 USDT = 1 USD)."""
    amount = Decimal(body.amount)
    if amount <= 0:
        raise ApiError(422, "INVALID_AMOUNT", "the amount must be above 0")
    async with transaction(request) as s:
        d = await _pending(s, deposit_id, actor)
        r = await ledger.deposit(s, login=d.account_login, amount_usd=amount, idempotency_key=f"usdt:{d.id}",
                                 reference=("USDT_DEPOSIT", str(d.id)), created_by=actor.id,
                                 description=f"USDT {d.network.value} deposit {d.tx_hash[:12]}")
        await _refuse_if_closed(s, d.account_login)
        d.status, d.amount_credited, d.comment = DepositStatus.APPROVED, amount, body.comment
        d.decided_at, d.decided_by, d.entry_id = datetime.now(UTC), actor.id, r.entry_id
        await s.flush()
        audit(s, actor_type=ActorType.ADMIN, actor_user_id=actor.id, action="deposit.approved",
              entity_type="deposit_request", entity_id=str(d.id),
              after={"claimed": d.amount_claimed, "credited": amount, "comment": body.comment, "entry": r.entry_id,
                     "login": d.account_login, "tx": d.tx_hash}, ip=client_ip(request))
        out = {**_row(d), "balance": str(r.balance)}
    return out


@router.post("/admin/deposits/{deposit_id}/reject")
async def reject(deposit_id: int, body: RejectIn, request: Request,
                 actor: User = Depends(require_roles(*STAFF_WRITE))) -> dict:
    async with transaction(request) as s:
        d = await _pending(s, deposit_id, actor)
        d.status, d.comment = DepositStatus.REJECTED, body.comment
        d.decided_at, d.decided_by = datetime.now(UTC), actor.id
        await s.flush()
        audit(s, actor_type=ActorType.ADMIN, actor_user_id=actor.id, action="deposit.rejected",
              entity_type="deposit_request", entity_id=str(d.id),
              after={"comment": body.comment, "login": d.account_login, "tx": d.tx_hash}, ip=client_ip(request))
        out = _row(d)
    return out
