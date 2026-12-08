"""The main wallet: the client's balance, history and transfers; the back office's list."""

from __future__ import annotations

from enum import StrEnum

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import String, cast, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.admin_ops import _market, _state
from app.api.deps import GLOBAL_READ, GLOBAL_WRITE, client_ip, current_user, limiter_of, require_roles, sessionmaker_of, transaction
from app.core.config import get_settings
from app.core.errors import ApiError
from app.models import JournalEntry, JournalLine, LedgerAccount, TradingAccount, User, Wallet
from app.models.enums import ActorType, LedgerPurpose
from app.services import wallet as svc
from app.services.audit import audit

router = APIRouter(prefix="/api/v1", tags=["wallet"])
PER_HOUR = 60


class Direction(StrEnum):
    TO_ACCOUNT = "TO_ACCOUNT"
    TO_WALLET = "TO_WALLET"


class TransferIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    direction: Direction
    login: int
    amount: str = Field(pattern=r"^\d{1,9}(\.\d{1,2})?$")  # USD, as a string: never a float
    request_id: str = Field(min_length=8, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")


async def _history(s: AsyncSession, number: int, limit: int) -> list[dict]:
    amount = (JournalLine.credit - JournalLine.debit).label("amount")
    inner = (select(JournalLine.id.label("line"), JournalEntry.id.label("entry"), JournalEntry.posted_at,
                    JournalEntry.entry_type, JournalEntry.description, JournalEntry.trading_account_login, amount,
                    func.sum(JournalLine.credit - JournalLine.debit).over(order_by=JournalLine.id).label("running"))
             .join(JournalEntry, JournalEntry.id == JournalLine.entry_id)
             .join(LedgerAccount, LedgerAccount.id == JournalLine.ledger_account_id)
             .where(LedgerAccount.wallet_number == number, LedgerAccount.purpose == LedgerPurpose.CLIENT_WALLET)
             .subquery())
    rows = (await s.execute(select(inner).order_by(inner.c.line.desc()).limit(limit))).all()
    return [{"entry_id": r.entry, "at": r.posted_at.isoformat(), "type": r.entry_type.value,
             "description": r.description, "login": r.trading_account_login, "amount": f"{r.amount:.2f}",
             "balance_after": f"{r.running:.2f}"} for r in rows]


@router.get("/wallet")
async def my_wallet(request: Request, limit: int = Query(default=200, ge=1, le=500),
                    user: User = Depends(current_user)) -> dict:
    async with transaction(request) as s:
        w = await svc.ensure_wallet(s, user.id)
        bal, credit = await svc.balance(s, w.number), await svc.credit_balance(s, w.number)
        return {"number": w.number, "balance": str(bal), "credit": str(credit), "available": str(bal + credit),
                "currency": "USD", "history": await _history(s, w.number, limit)}


@router.post("/wallet/transfer")
async def transfer(body: TransferIn, request: Request, user: User = Depends(current_user)) -> dict:
    if not get_settings().manual_transfers:
        raise ApiError(403, "TRANSFERS_OFF", "there is no transfer: your wallet money is used by any account you trade in")
    lim = limiter_of(request)
    if lim is not None and (wait := await lim.consume("transfer", str(user.id), PER_HOUR, 3600)) is not None:
        raise ApiError(429, "TOO_MANY_REQUESTS", "too many transfers; try again later",
                       headers={"Retry-After": str(wait)})
    market = _market(request)
    async with transaction(request) as s:
        async def state(acct: TradingAccount):
            return await _state(s, market, acct, live_only=True)

        entry, created = await svc.transfer(
            s, user_id=user.id, login=body.login, amount_usd=body.amount,
            to_account=body.direction == Direction.TO_ACCOUNT,
            idempotency_key=f"xfer:{user.id}:{body.request_id}", state=state)
        w = await svc.ensure_wallet(s, user.id)
        account = await s.get(TradingAccount, body.login)
        await s.refresh(account, ["balance"])
        if created:
            audit(s, actor_type=ActorType.USER, actor_user_id=user.id, action="wallet.transfer",
                  entity_type="wallet", entity_id=str(w.number),
                  after={"direction": body.direction, "login": body.login, "amount_usd": body.amount,
                         "entry": entry.id}, ip=client_ip(request))
        out = {"entry_id": entry.id, "created": created, "wallet_balance": str(await svc.balance(s, w.number)),
               "account_balance": str(account.balance)}
    return out


# ------------------------------------------------------------------ back office
@router.get("/admin/client-wallets")
async def client_wallets(request: Request, q: str = Query(default="", max_length=100),
                         limit: int = Query(default=200, ge=1, le=500),
                         _: User = Depends(require_roles(*GLOBAL_READ))) -> dict:
    """Every client's main wallet with its balance, and the total held in all of them."""
    sums = (select(LedgerAccount.wallet_number.label("number"),
                   func.sum(JournalLine.credit - JournalLine.debit).label("balance"))
            .join(JournalLine, JournalLine.ledger_account_id == LedgerAccount.id)
            .where(LedgerAccount.purpose == LedgerPurpose.CLIENT_WALLET).group_by(LedgerAccount.wallet_number)
            .subquery())
    bonus = (select(LedgerAccount.wallet_number.label("number"),
                    func.sum(JournalLine.credit - JournalLine.debit).label("credit"))
             .join(JournalLine, JournalLine.ledger_account_id == LedgerAccount.id)
             .where(LedgerAccount.purpose == LedgerPurpose.WALLET_CREDIT).group_by(LedgerAccount.wallet_number)
             .subquery())
    stmt = (select(Wallet.number, User.email, User.full_name, func.coalesce(sums.c.balance, 0),
                   func.coalesce(bonus.c.credit, 0))
            .join(User, User.id == Wallet.user_id).outerjoin(sums, sums.c.number == Wallet.number)
            .outerjoin(bonus, bonus.c.number == Wallet.number))
    if q.strip():
        escaped = q.strip().replace("\\", "\\\\").replace("%", r"\%").replace("_", r"\_")
        like = f"%{escaped}%"
        stmt = stmt.where(or_(cast(Wallet.number, String).like(like, escape="\\"),
                              User.email.ilike(like, escape="\\"), User.full_name.ilike(like, escape="\\")))
    async with sessionmaker_of(request)() as s:
        rows = (await s.execute(stmt.order_by(Wallet.number.desc()).limit(limit))).all()
        total = await s.scalar(select(func.coalesce(func.sum(sums.c.balance), 0)))
    return {"total": f"{total:.2f}",
            "wallets": [{"number": n, "email": e, "name": name, "balance": f"{b:.2f}", "credit": f"{c:.2f}"}
                        for n, e, name, b, c in rows]}


@router.get("/admin/client-wallets/{number}")
async def client_wallet(number: int, request: Request, _: User = Depends(require_roles(*GLOBAL_READ))) -> dict:
    async with sessionmaker_of(request)() as s:
        w = await s.get(Wallet, number)
        if w is None:
            raise ApiError(404, "WALLET_NOT_FOUND", "no such wallet")
        return {"number": number, "balance": str(await svc.balance(s, number)),
                "credit": str(await svc.credit_balance(s, number)), "history": await _history(s, number, 500)}


class CreditIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    add: bool
    amount: str = Field(pattern=r"^\d{1,9}(\.\d{1,2})?$")  # USD, as a string: never a float
    comment: str = Field(min_length=3, max_length=180)
    request_id: str = Field(min_length=8, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")


@router.post("/admin/client-wallets/{number}/credit")
async def wallet_credit(number: int, body: CreditIn, request: Request,
                        actor: User = Depends(require_roles(*GLOBAL_WRITE))) -> dict:
    """Add bonus credit to a client's wallet (any of their accounts can trade with it, it can never be
    withdrawn) or take back what is still in the wallet."""
    async with transaction(request) as s:
        w = await s.get(Wallet, number)
        if w is None:
            raise ApiError(404, "WALLET_NOT_FOUND", "no such wallet")
        if w.user_id == actor.id:
            raise ApiError(403, "SELF_DEALING", "you cannot credit your own wallet")
        entry, created = await svc.credit_change(
            s, user_id=w.user_id, amount_usd=body.amount, add=body.add, idempotency_key=f"admin:{body.request_id}",
            created_by=actor.id, description=f"{'credit added' if body.add else 'credit removed'}: {body.comment}")
        if created:
            audit(s, actor_type=ActorType.ADMIN, actor_user_id=actor.id,
                  action="wallet.credit_in" if body.add else "wallet.credit_out", entity_type="wallet",
                  entity_id=str(number), after={"amount": body.amount, "comment": body.comment, "entry": entry.id},
                  ip=client_ip(request))
        return {"entry_id": entry.id, "created": created, "credit": str(await svc.credit_balance(s, number))}
