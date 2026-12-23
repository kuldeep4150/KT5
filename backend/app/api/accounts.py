from __future__ import annotations

from fastapi import APIRouter, Depends, Query, Request, status
from sqlalchemy import func, select

from app.api.deps import client_ip, current_user, sessionmaker_of, transaction
from app.core.errors import ApiError
from app.models import AccountGroup, JournalEntry, JournalLine, LedgerAccount, TradingAccount, User
from app.schemas import AccountOut, AccountStateOut, LedgerLineOut, OpenAccountIn, PositionValueOut
from app.services.account_state import compute
from app.services.accounts import accounts_for_user, open_account

router = APIRouter(prefix="/api/v1/accounts", tags=["accounts"])


def account_out(a: TradingAccount, group: str) -> AccountOut:
    return AccountOut(login=a.login, account_type=a.account_type, currency=a.currency, group=group,
                      leverage=a.leverage, status=a.status, trade_allowed=a.trade_allowed,
                      balance=a.balance, credit=a.credit, created_at=a.created_at)


@router.post("", response_model=AccountOut, status_code=status.HTTP_201_CREATED)
async def create(body: OpenAccountIn, request: Request, user: User = Depends(current_user)) -> AccountOut:
    if body.account_type != "STANDARD":
        raise ApiError(400, "ACCOUNT_TYPE_UNAVAILABLE", "Only Standard accounts can be opened.")
    async with transaction(request) as s:
        acct = await open_account(s, user=user, account_type=body.account_type, leverage=body.leverage,
                                  ip=client_ip(request))
        await s.refresh(acct)  # server-side defaults (created_at, balance projection)
        group = await s.scalar(select(AccountGroup.name).where(AccountGroup.id == acct.group_id))
        out = account_out(acct, group or "")
    return out


@router.get("", response_model=list[AccountOut])
async def list_mine(request: Request, user: User = Depends(current_user)) -> list[AccountOut]:
    async with sessionmaker_of(request)() as s:
        return [account_out(a, g) for a, g in await accounts_for_user(s, user.id)]


@router.get("/{login}", response_model=AccountOut)
async def get_mine(login: int, request: Request, user: User = Depends(current_user)) -> AccountOut:
    async with sessionmaker_of(request)() as s:
        row = (await s.execute(select(TradingAccount, AccountGroup.name)
                               .join(AccountGroup, AccountGroup.id == TradingAccount.group_id)
                               .where(TradingAccount.login == login))).first()
    if row is None or row[0].user_id != user.id:  # same answer for "missing" and "not yours"
        raise ApiError(404, "ACCOUNT_NOT_FOUND", "no such account")
    return account_out(row[0], row[1])


async def _owned(s, login: int, user: User) -> tuple[TradingAccount, str]:
    row = (await s.execute(select(TradingAccount, AccountGroup.name)
                           .join(AccountGroup, AccountGroup.id == TradingAccount.group_id)
                           .where(TradingAccount.login == login))).first()
    if row is None or row[0].user_id != user.id:
        raise ApiError(404, "ACCOUNT_NOT_FOUND", "no such account")
    return row[0], row[1]


@router.get("/{login}/state", response_model=AccountStateOut)
async def state(login: int, request: Request, user: User = Depends(current_user)) -> AccountStateOut:
    """Live summary bar: priced with the account's own group (what it would close at)."""
    market = getattr(request.app.state, "market", None)
    if market is None or market.rates is None:
        raise ApiError(503, "MARKET_UNAVAILABLE", "market data not available")
    async with sessionmaker_of(request)() as s:
        acct, group = await _owned(s, login, user)
        gid = market.pricing().group_id(group)

        def quote(symbol: str):
            q = market.prices.display(gid, symbol) if gid is not None else None
            return None if q is None else (q.bid, q.ask)

        st = await compute(s, acct, quote, market.display_rates or market.rates)
        hold = (await s.get(AccountGroup, acct.group_id)).min_close_seconds or 0
    return AccountStateOut(min_close_seconds=hold, 
        login=login, currency=acct.currency, balance=st.balance, credit=st.credit, floating=st.floating,
        swap=st.swap, equity=st.equity, margin=st.margin, free_margin=st.free_margin,
        margin_level=st.margin_level, complete=st.complete, margin_call=acct.margin_call_active,
        unpriced=list(st.unpriced),
        positions=[PositionValueOut(ticket=v.ticket, price_current=v.price_current, profit=v.profit)
                   for v in st.positions])


@router.get("/{login}/ledger", response_model=list[LedgerLineOut])
async def ledger(login: int, request: Request, limit: int = Query(default=100, ge=1, le=500),
                 offset: int = Query(default=0, ge=0),
                 user: User = Depends(current_user)) -> list[LedgerLineOut]:
    """Money history (deposits, withdrawals, credit, trade results...), newest first,
    with the running balance after each line."""
    amount = (JournalLine.credit - JournalLine.debit).label("amount")
    inner = (select(JournalLine.id.label("line_id"), JournalEntry.id.label("entry_id"), JournalEntry.posted_at,
                    JournalEntry.entry_type, JournalEntry.description, JournalEntry.reference_type,
                    JournalEntry.reference_id, LedgerAccount.purpose, amount,
                    func.sum(JournalLine.credit - JournalLine.debit)
                    .over(partition_by=LedgerAccount.id, order_by=JournalLine.id).label("running"))
             .join(JournalEntry, JournalEntry.id == JournalLine.entry_id)
             .join(LedgerAccount, LedgerAccount.id == JournalLine.ledger_account_id)
             .where(LedgerAccount.trading_account_login == login)
             .subquery())  # window computed over ALL lines before paginating
    async with sessionmaker_of(request)() as s:
        await _owned(s, login, user)
        rows = (await s.execute(select(inner).order_by(inner.c.line_id.desc()).limit(limit).offset(offset))).all()
    return [LedgerLineOut(
        entry_id=r.entry_id, posted_at=r.posted_at, entry_type=r.entry_type.value
        if hasattr(r.entry_type, "value") else str(r.entry_type), description=r.description,
        reference=f"{r.reference_type}:{r.reference_id}" if r.reference_type else None,
        ledger="CREDIT" if str(getattr(r.purpose, "value", r.purpose)) == "CLIENT_CREDIT" else "BALANCE",
        amount=r.amount, balance_after=r.running) for r in rows]
