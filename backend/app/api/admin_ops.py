"""Back-office: client accounts, money operations, forced closes (docs/admin.md).

Rules:
* staff read; only ADMIN / SUPERADMIN write
* nobody moves money on, or force-closes, an account they own (no self-dealing)
* every money operation needs a comment and a client-generated request_id
  (a retry of the same request posts nothing twice) and writes an audit row
  in the same transaction as the ledger entry
"""

from __future__ import annotations

from enum import StrEnum

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import String, cast, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.api.deps import STAFF_READ, STAFF_WRITE, client_ip, require_roles, sessionmaker_of, transaction
from app.api.scope import check_login, own_clients, scoped
from app.core.errors import ApiError
from app.models import (
    AccountGroup,
    Instrument,
    JournalEntry,
    JournalLine,
    LedgerAccount,
    Position,
    TradingAccount,
    User,
)
from app.models.enums import (
    AccountStatus,
    ActorType,
    JournalEntryType,
    LedgerPurpose,
    PositionStatus,
    TradeReason,
)
from app.services import ledger
from app.services.account_state import compute
from app.services.audit import audit

router = APIRouter(prefix="/api/v1/admin", tags=["admin-accounts"])


class MoneyOp(StrEnum):
    DEPOSIT = "deposit"  # USD
    WITHDRAW = "withdraw"  # USD
    CREDIT_IN = "credit_in"  # account currency
    CREDIT_OUT = "credit_out"
    ADJUST_ADD = "adjust_add"
    ADJUST_REMOVE = "adjust_remove"


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class MoneyIn(_In):
    operation: MoneyOp
    amount: str = Field(pattern=r"^\d{1,13}(\.\d{1,2})?$")  # string: never a float
    comment: str = Field(min_length=3, max_length=180)
    request_id: str = Field(min_length=8, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")


class ReasonIn(_In):
    comment: str = Field(min_length=3, max_length=180)


async def _foreign_account(s: AsyncSession, login: int, actor: User) -> TradingAccount:
    acct = await s.get(TradingAccount, login)
    if acct is None:
        raise ApiError(404, "ACCOUNT_NOT_FOUND", "no such account")
    await check_login(s, actor, login)
    if acct.user_id == actor.id:
        raise ApiError(403, "SELF_DEALING", "you cannot operate on your own account")
    return acct


async def _refuse_if_closed(s: AsyncSession, login: int) -> None:
    """Call after a posting that created an entry (it holds the account lock): raising rolls it back.
    Replays post nothing, so a retry still gets its original answer after the account is closed."""
    if await s.scalar(select(TradingAccount.status).where(TradingAccount.login == login)) == AccountStatus.CLOSED:
        raise ApiError(409, "ACCOUNT_CLOSED", "account is closed: reopen it before moving money")


def _market(request: Request):
    m = getattr(request.app.state, "market", None)
    if m is None or m.rates is None:
        raise ApiError(503, "MARKET_UNAVAILABLE", "market data not available")
    return m


async def _state(s: AsyncSession, market, acct: TradingAccount, *, live_only: bool):
    group = await s.get(AccountGroup, acct.group_id)
    gid = market.pricing().group_id(group.name)

    def quote(symbol: str):
        if gid is None:
            return None
        if live_only:  # money decisions never use an old price
            r = market.prices.executable(gid, symbol, closing=True)
            return (r.quote.bid, r.quote.ask) if r.ok else None
        q = market.prices.display(gid, symbol)
        return None if q is None else (q.bid, q.ask)

    rates = market.rates if live_only else (market.display_rates or market.rates)
    return await compute(s, acct, quote, rates)


# ------------------------------------------------------------------ search / detail
@router.get("/accounts")
async def search_accounts(request: Request, q: str = Query(default="", max_length=100),
                          limit: int = Query(default=50, ge=1, le=200),
                          actor: User = Depends(require_roles(*STAFF_READ))) -> list[dict]:
    """By account number, email or name (matched literally)."""
    referrer = aliased(User)
    stmt = (select(TradingAccount, User.email, User.full_name, AccountGroup.name,
                   referrer.full_name, referrer.referral_code, referrer.client_id)
            .join(User, User.id == TradingAccount.user_id)
            .join(AccountGroup, AccountGroup.id == TradingAccount.group_id)
            .outerjoin(referrer, referrer.id == User.referred_by_id))
    if (mine := own_clients(actor)) is not None:
        stmt = stmt.where(mine)
    if q.strip():
        escaped = q.strip().replace("\\", "\\\\").replace("%", r"\%").replace("_", r"\_")
        like = f"%{escaped}%"
        stmt = stmt.where(or_(cast(TradingAccount.login, String).like(like, escape="\\"),
                              User.email.ilike(like, escape="\\"), User.full_name.ilike(like, escape="\\")))
    async with sessionmaker_of(request)() as s:
        rows = (await s.execute(stmt.order_by(TradingAccount.login.desc()).limit(limit))).all()
    return [{"login": a.login, "email": email, "name": name, "group": group, "currency": a.currency.value,
             "balance": str(a.balance), "credit": str(a.credit), "status": a.status.value,
             "trade_allowed": a.trade_allowed, "margin_call": a.margin_call_active,
             "referred_by": ref_name, "referred_by_code": ref_code, "referred_by_client_id": ref_client_id}
            for a, email, name, group, ref_name, ref_code, ref_client_id in rows]


@router.get("/accounts/{login}")
async def account_detail(login: int, request: Request, actor: User = Depends(require_roles(*STAFF_READ))) -> dict:
    market = _market(request)
    async with sessionmaker_of(request)() as s:
        await check_login(s, actor, login)
        acct = await s.get(TradingAccount, login)
        if acct is None:
            raise ApiError(404, "ACCOUNT_NOT_FOUND", "no such account")
        owner = await s.get(User, acct.user_id)
        group = await s.get(AccountGroup, acct.group_id)
        state = await _state(s, market, acct, live_only=False)
        values = {v.ticket: v for v in state.positions}
        positions = (await s.execute(
            select(Position, Instrument.symbol).join(Instrument, Instrument.id == Position.instrument_id)
            .where(Position.account_login == login, Position.status == PositionStatus.OPEN)
            .order_by(Position.ticket))).all()
        lines = (await s.execute(
            select(JournalEntry, LedgerAccount.purpose, (JournalLine.credit - JournalLine.debit))
            .join(JournalLine, JournalLine.entry_id == JournalEntry.id)
            .join(LedgerAccount, LedgerAccount.id == JournalLine.ledger_account_id)
            .where(LedgerAccount.trading_account_login == login)
            .order_by(JournalLine.id.desc()).limit(100))).all()
        reversed_ids = set((await s.scalars(
            select(JournalEntry.reverses_entry_id).where(JournalEntry.trading_account_login == login,
                                                         JournalEntry.reverses_entry_id.is_not(None)))).all())
    return {
        "login": login, "currency": acct.currency.value, "group": group.name, "leverage": acct.leverage,
        "commission_per_lot": None if acct.commission_per_lot is None else str(acct.commission_per_lot),
        "group_commission_per_lot": str(group.commission_per_lot),
        "max_leverage": group.max_leverage, "status": acct.status.value, "trade_allowed": acct.trade_allowed,
        "owner": {"id": str(owner.id), "email": owner.email, "name": owner.full_name, "status": owner.status.value,
                  "kyc": owner.kyc_status.value},
        "own_account": owner.id == actor.id,
        "state": {"balance": str(state.balance), "credit": str(state.credit), "equity": str(state.equity),
                  "margin": str(state.margin), "free_margin": str(state.free_margin),
                  "margin_level": None if state.margin_level is None else str(state.margin_level),
                  "floating": str(state.floating), "complete": state.complete},
        "positions": [{"ticket": p.ticket, "symbol": sym, "side": p.side.value, "volume": f"{p.volume:.2f}",
                       "price_open": str(p.price_open.normalize()),
                       "profit": None if (v := values.get(p.ticket)) is None or v.profit is None else str(v.profit)}
                      for p, sym in positions],
        "ledger": [{"entry_id": e.id, "at": e.posted_at.isoformat(), "type": e.entry_type.value,
                    "ledger": "CREDIT" if purpose == LedgerPurpose.CLIENT_CREDIT else "BALANCE",
                    "amount": str(amount), "description": e.description, "reversed": e.id in reversed_ids,
                    "reversible": e.entry_type.value not in ("REVERSAL", "TRADE_PNL", "TRANSFER")
                    and e.id not in reversed_ids
                   and e.reference_type != "USDT_WITHDRAWAL"}  # undone on the Withdrawals screen
                   for e, purpose, amount in lines],
    }


# ------------------------------------------------------------------ money
@router.post("/accounts/{login}/money")
async def money(login: int, body: MoneyIn, request: Request,
                actor: User = Depends(require_roles(*STAFF_WRITE))) -> dict:
    key = f"admin:{body.request_id}"
    description = f"{body.operation.value}: {body.comment}"
    async with transaction(request) as s:
        await _foreign_account(s, login, actor)
        common = dict(login=login, idempotency_key=key, created_by=actor.id, description=description)
        match body.operation:
            case MoneyOp.DEPOSIT:
                r = await ledger.deposit(s, amount_usd=body.amount, **common)
            case MoneyOp.WITHDRAW:
                market = _market(request)

                async def state(acct: TradingAccount):
                    return await _state(s, market, acct, live_only=True)

                r = await ledger.withdraw(s, amount_usd=body.amount, state=state, **common)
            case MoneyOp.CREDIT_IN:
                r = await ledger.credit_in(s, amount=body.amount, **common)
            case MoneyOp.CREDIT_OUT:
                r = await ledger.credit_out(s, amount=body.amount, **common)
            case MoneyOp.ADJUST_ADD | MoneyOp.ADJUST_REMOVE:
                r = await ledger.adjust(s, amount=body.amount,
                                        credit_client=body.operation == MoneyOp.ADJUST_ADD, **common)
        if r.created:
            await _refuse_if_closed(s, login)
            audit(s, actor_type=ActorType.ADMIN, actor_user_id=actor.id, action=f"money.{body.operation.value}",
                  entity_type="trading_account", entity_id=str(login),
                  after={"amount": body.amount, "comment": body.comment, "entry": r.entry_id,
                         "balance": r.balance, "credit": r.credit}, ip=client_ip(request))
    return {"entry_id": r.entry_id, "created": r.created, "balance": str(r.balance), "credit": str(r.credit)}


@router.post("/accounts/{login}/ledger/{entry_id}/reverse")
async def reverse_entry(login: int, entry_id: int, body: ReasonIn, request: Request,
                        actor: User = Depends(require_roles(*STAFF_WRITE))) -> dict:
    async with transaction(request) as s:
        await _foreign_account(s, login, actor)
        owner = await s.scalar(select(JournalEntry.trading_account_login).where(JournalEntry.id == entry_id))
        if owner != login:
            raise ApiError(404, "ENTRY_NOT_FOUND", "no such journal entry on this account")
        made = (await s.execute(select(JournalEntry.reference_type, JournalEntry.entry_type)
                                .where(JournalEntry.id == entry_id))).first()
        if made is not None and made.reference_type == "USDT_WITHDRAWAL":
            raise ApiError(409, "NOT_REVERSIBLE", "this is a withdrawal request: reject it on the Withdrawals screen")
        if made is not None and made.entry_type == JournalEntryType.TRANSFER:
            raise ApiError(409, "NOT_REVERSIBLE", "a wallet transfer is undone by transferring the money back")
        r = await ledger.reverse(s, entry_id=entry_id, created_by=actor.id, reason=body.comment)
        if r.created:
            await _refuse_if_closed(s, login)
            audit(s, actor_type=ActorType.ADMIN, actor_user_id=actor.id, action="money.reverse",
                  entity_type="trading_account", entity_id=str(login),
                  after={"reversed_entry": entry_id, "entry": r.entry_id, "comment": body.comment,
                         "balance": r.balance}, ip=client_ip(request))
    return {"entry_id": r.entry_id, "created": r.created, "balance": str(r.balance), "credit": str(r.credit)}


# ------------------------------------------------------------------ dealing
@router.post("/accounts/{login}/positions/{ticket}/close")
async def force_close(login: int, ticket: int, body: ReasonIn, request: Request,
                      actor: User = Depends(require_roles(*STAFF_WRITE))) -> dict:
    """Close a client's position at the live market price (deal reason ADMIN)."""
    engine = getattr(request.app.state, "engine", None)
    if engine is None:
        raise ApiError(503, "TRADING_UNAVAILABLE", "trading engine not available")
    async with transaction(request) as s:
        await _foreign_account(s, login, actor)
        r = await engine.close(s, login=login, ticket=ticket, reason=TradeReason.ADMIN)
        audit(s, actor_type=ActorType.ADMIN, actor_user_id=actor.id, action="position.force_close",
              entity_type="position", entity_id=str(ticket),
              after={"login": login, "deal": r.deal_ticket, "price": r.price, "profit": r.profit,
                     "comment": body.comment}, ip=client_ip(request))
    return {"deal_ticket": r.deal_ticket, "price": str(r.price), "profit": str(r.profit), "balance": str(r.balance)}


async def open_position_count(s: AsyncSession, instrument_id: int) -> int:
    return await s.scalar(select(func.count()).select_from(Position).where(
        Position.instrument_id == instrument_id, Position.status == PositionStatus.OPEN)) or 0


# ------------------------------------------------------------------ every open position
@router.get("/positions")
async def all_open_positions(request: Request, actor: User = Depends(require_roles(*STAFF_READ))) -> list[dict]:
    """Every client's open positions in one list, each with the client and account figures (live valuation)."""
    market = _market(request)
    out: list[dict] = []
    async with sessionmaker_of(request)() as s:
        accounts = (await s.execute(
            select(TradingAccount, User.email, User.full_name, AccountGroup.name)
            .join(User, User.id == TradingAccount.user_id)
            .join(AccountGroup, AccountGroup.id == TradingAccount.group_id)
            .where(TradingAccount.login.in_(select(Position.account_login).where(Position.status == PositionStatus.OPEN)),
                   *([own_clients(actor)] if scoped(actor) else []))
            .order_by(TradingAccount.login))).all()
        for acct, email, name, group in accounts:
            state = await _state(s, market, acct, live_only=False)
            values = {v.ticket: v for v in state.positions}
            rows = (await s.execute(
                select(Position, Instrument.symbol).join(Instrument, Instrument.id == Position.instrument_id)
                .where(Position.account_login == acct.login, Position.status == PositionStatus.OPEN)
                .order_by(Position.ticket))).all()
            for p, sym in rows:
                v = values.get(p.ticket)
                out.append({
                    "ticket": p.ticket, "login": acct.login, "name": name, "email": email, "group": group,
                    "currency": acct.currency.value, "leverage": acct.leverage, "symbol": sym, "side": p.side.value,
                    "volume": f"{p.volume:.2f}", "price_open": str(p.price_open.normalize()),
                    "price_current": None if v is None or v.price_current is None else str(v.price_current),
                    "sl": None if p.sl is None else str(p.sl.normalize()), "tp": None if p.tp is None else str(p.tp.normalize()),
                    "profit": None if v is None or v.profit is None else str(v.profit),
                    "swap": str(p.swap), "commission": str(p.commission), "margin": str(p.margin),
                    "opened_at": p.opened_at.isoformat(),
                    "balance": str(state.balance), "credit": str(state.credit), "equity": str(state.equity),
                    "free_margin": str(state.free_margin),
                    "margin_level": None if state.margin_level is None else str(state.margin_level),
                })
    return out
