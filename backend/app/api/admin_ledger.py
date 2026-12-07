"""Back office: one money ledger per account currency, so Standard (USD) and Cent (USC) accounts
are never mixed in a list or a total. Read only."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy import String, cast, func, or_, select

from app.api.deps import GLOBAL_READ, require_roles, sessionmaker_of
from app.core.errors import ApiError
from app.models import JournalEntry, JournalLine, LedgerAccount, TradingAccount, User
from app.models.enums import Currency, JournalEntryType, LedgerPurpose

router = APIRouter(prefix="/api/v1/admin", tags=["admin-ledger"])


@router.get("/ledger")
async def ledger(request: Request, currency: Currency,
                 entry_type: JournalEntryType | None = None,
                 q: str = Query(default="", max_length=100),
                 start: date | None = None, end: date | None = None,
                 limit: int = Query(default=200, ge=1, le=500), offset: int = Query(default=0, ge=0),
                 _: User = Depends(require_roles(*GLOBAL_READ))) -> dict:
    """Client money movements in one currency, newest first, with totals per type for the same
    filter (not just the page shown) and what clients of that currency hold now.
    `q` = account number, email or name; `start` and `end` are UTC days, both included."""
    if start is not None and end is not None and end < start:
        raise ApiError(422, "INVALID_PERIOD", "the end date is before the start date")
    amount = JournalLine.credit - JournalLine.debit  # signed, from the client's side
    where = [TradingAccount.currency == currency]
    if entry_type is not None:
        where.append(JournalEntry.entry_type == entry_type)
    if q.strip():
        escaped = q.strip().replace("\\", "\\\\").replace("%", r"\%").replace("_", r"\_")
        like = f"%{escaped}%"
        where.append(or_(cast(TradingAccount.login, String).like(like, escape="\\"),
                         User.email.ilike(like, escape="\\"), User.full_name.ilike(like, escape="\\")))
    if start is not None:
        where.append(JournalEntry.posted_at >= datetime(start.year, start.month, start.day, tzinfo=UTC))
    if end is not None:
        where.append(JournalEntry.posted_at < datetime(end.year, end.month, end.day, tzinfo=UTC) + timedelta(days=1))

    def lines(*columns):
        return (select(*columns).select_from(JournalLine)
                .join(JournalEntry, JournalEntry.id == JournalLine.entry_id)
                .join(LedgerAccount, LedgerAccount.id == JournalLine.ledger_account_id)
                .join(TradingAccount, TradingAccount.login == LedgerAccount.trading_account_login)
                .join(User, User.id == TradingAccount.user_id)
                .where(*where))

    async with sessionmaker_of(request)() as s:
        rows = (await s.execute(
            lines(JournalLine.id, JournalEntry.id.label("entry"), JournalEntry.posted_at, JournalEntry.entry_type,
                  JournalEntry.description, LedgerAccount.purpose, amount.label("amount"), TradingAccount.login,
                  User.email)
            .order_by(JournalLine.id.desc()).limit(limit).offset(offset))).all()
        totals = (await s.execute(
            lines(JournalEntry.entry_type, LedgerAccount.purpose, func.count().label("n"), func.sum(amount))
            .group_by(JournalEntry.entry_type, LedgerAccount.purpose)
            .order_by(JournalEntry.entry_type, LedgerAccount.purpose))).all()
        held = (await s.execute(
            select(func.count(), func.coalesce(func.sum(TradingAccount.balance), 0),
                   func.coalesce(func.sum(TradingAccount.credit), 0))
            .where(TradingAccount.currency == currency))).one()

    def side(purpose: LedgerPurpose) -> str:
        return "CREDIT" if purpose == LedgerPurpose.CLIENT_CREDIT else "BALANCE"

    return {
        "currency": currency.value,
        "accounts": held[0], "balance": f"{held[1]:.2f}", "credit": f"{held[2]:.2f}",
        "totals": [{"type": t.value, "ledger": side(p), "count": n, "amount": f"{v:.2f}"} for t, p, n, v in totals],
        "rows": [{"id": r.id, "entry_id": r.entry, "at": r.posted_at.isoformat(), "type": r.entry_type.value,
                  "ledger": side(r.purpose), "amount": f"{r.amount:.2f}", "login": r.login, "email": r.email,
                  "description": r.description} for r in rows],
    }
