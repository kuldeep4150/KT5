"""Back-office risk views (staff read)."""

from __future__ import annotations

from decimal import Decimal

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy import case, func, select

from app.api.deps import GLOBAL_READ, require_roles, sessionmaker_of
from app.core.errors import ApiError
from app.models import AccountGroup, Instrument, Position, RiskEvent, TradingAccount, User
from app.models.enums import PositionStatus, Side

router = APIRouter(prefix="/api/v1/admin/risk", tags=["admin-risk"])


@router.get("/accounts")
async def accounts_at_risk(request: Request, limit: int = Query(default=100, ge=1, le=1000),
                           _: User = Depends(require_roles(*GLOBAL_READ))) -> list[dict[str, object]]:
    """Accounts with open positions, lowest margin level first (live valuation)."""
    risk = getattr(request.app.state, "risk", None)
    if risk is None:
        raise ApiError(503, "RISK_UNAVAILABLE", "risk engine not available")
    rows = await risk.scan()
    rows.sort(key=lambda r: (r.state.margin_level is None, r.state.margin_level or Decimal(0)))
    return [{"login": r.login, "group": r.group, "currency": r.state.currency, "balance": str(r.state.balance),
             "credit": str(r.state.credit), "equity": str(r.state.equity), "margin": str(r.state.margin),
             "free_margin": str(r.state.free_margin),
             "margin_level": None if r.state.margin_level is None else str(r.state.margin_level),
             "margin_call_level": str(r.margin_call_level), "stop_out_level": str(r.stop_out_level),
             "margin_call_active": r.margin_call_active, "complete": r.state.complete,
             "unpriced": list(r.state.unpriced)} for r in rows[:limit]]


def _lots(v: Decimal) -> str:
    """At least two decimals, more only when a cent position needs them (never 0.01000000)."""
    v = Decimal(v)
    short = v.quantize(Decimal("0.01"))
    return str(short) if short == v else format(v.normalize(), "f")


@router.get("/exposure")
async def exposure(request: Request, _: User = Depends(require_roles(*GLOBAL_READ))) -> list[dict[str, object]]:
    """B-book exposure per symbol, in STANDARD lots (a cent lot counts 0.01).
    `house_net_lots` is the house's side: the opposite of the clients'."""
    lots = Position.volume * AccountGroup.lot_multiplier
    buy = func.coalesce(func.sum(case((Position.side == Side.BUY, lots), else_=0)), 0)
    sell = func.coalesce(func.sum(case((Position.side == Side.SELL, lots), else_=0)), 0)
    async with sessionmaker_of(request)() as s:
        rows = (await s.execute(select(Instrument.symbol, buy, sell, func.count())
                                .join(Instrument, Instrument.id == Position.instrument_id)
                                .join(TradingAccount, TradingAccount.login == Position.account_login)
                                .join(AccountGroup, AccountGroup.id == TradingAccount.group_id)
                                .where(Position.status == PositionStatus.OPEN)
                                .group_by(Instrument.symbol).order_by(Instrument.symbol))).all()
    return [{"symbol": sym, "client_buy_lots": _lots(b), "client_sell_lots": _lots(sl),
             "client_net_lots": _lots(b - sl), "house_net_lots": _lots(sl - b), "positions": n}
            for sym, b, sl, n in rows]


@router.get("/events")
async def events(request: Request, login: int | None = None, limit: int = Query(default=100, ge=1, le=1000),
                 _: User = Depends(require_roles(*GLOBAL_READ))) -> list[dict[str, object]]:
    q = select(RiskEvent).order_by(RiskEvent.id.desc()).limit(limit)
    if login is not None:
        q = q.where(RiskEvent.account_login == login)
    async with sessionmaker_of(request)() as s:
        rows = (await s.scalars(q)).all()
    return [{"id": e.id, "login": e.account_login, "type": e.event_type.value, "position": e.position_ticket,
             "balance": str(e.balance), "equity": str(e.equity), "margin": str(e.margin),
             "margin_level": None if e.margin_level is None else str(e.margin_level), "details": e.details,
             "at": e.created_at.isoformat()} for e in rows]
