"""Back-office: house overview, price-feed health and the audit log (staff read)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy import case, func, select, text, true

from app.api.deps import GLOBAL_READ, require_roles, sessionmaker_of
from app.core.config import get_settings
from app.models import AuditLog, BridgeEvent, BridgeSource, Deal, Instrument, Position, TradingAccount, User
from app.models.enums import BridgeStatus, PositionStatus

router = APIRouter(prefix="/api/v1/admin", tags=["admin-system"])


@router.get("/overview")
async def overview(request: Request, _: User = Depends(require_roles(*GLOBAL_READ))) -> dict:
    async with sessionmaker_of(request)() as s:
        house = (await s.execute(text(
            # every client's main wallet is its own ledger: they are shown as one total
            "SELECT currency, purpose, kind, sum(balance) AS balance FROM v_ledger_account_balances "
            "WHERE trading_account_login IS NULL GROUP BY currency, purpose, kind ORDER BY currency, purpose"))).all()
        drift = (await s.execute(text("SELECT count(*) FROM v_account_balance_drift"))).scalar()
        users = await s.scalar(select(func.count()).select_from(User))
        accounts = await s.scalar(select(func.count()).select_from(TradingAccount))
        positions = await s.scalar(select(func.count()).select_from(Position)
                                   .where(Position.status == PositionStatus.OPEN))
        client = (await s.execute(select(TradingAccount.currency, func.sum(TradingAccount.balance),
                                         func.sum(TradingAccount.credit))
                                  .group_by(TradingAccount.currency))).all()
    return {"users": users, "accounts": accounts, "open_positions": positions,
            "ledger_drift": drift,  # must be 0: anything else means balances disagree with the ledger
            "client_funds": [{"currency": c.value, "balance": str(b), "credit": str(cr)} for c, b, cr in client],
            "house": [{"currency": r.currency, "purpose": r.purpose, "kind": r.kind, "balance": str(r.balance)}
                      for r in house]}


def _usd(value: Decimal, currency: object) -> Decimal:
    """Cent accounts (USC) count a hundred cents to the dollar: everything here is added up in USD."""
    return Decimal(value) / 100 if str(getattr(currency, "value", currency)) == "USC" else Decimal(value)


@router.get("/performance")
async def performance(request: Request, _: User = Depends(require_roles(*GLOBAL_READ))) -> dict:
    """How the clients are doing, in USD: the running (floating) result of open positions right now,
    and the realized result of closed trades for today, 7 days, 30 days and all time.
    B-book: what clients win the house loses and the other way round; commission is the house's income."""
    now = datetime.now(UTC)
    cuts = {"today": now.replace(hour=0, minute=0, second=0, microsecond=0), "week": now - timedelta(days=7),
            "month": now - timedelta(days=30), "all": None}
    cols = []
    for cut in cuts.values():
        cond = true() if cut is None else Deal.executed_at >= cut
        cols += [func.coalesce(func.sum(case((cond, f), else_=0)), 0) for f in (Deal.profit, Deal.swap, Deal.commission)]
    async with sessionmaker_of(request)() as s:
        rows = (await s.execute(select(TradingAccount.currency, *cols).select_from(Deal)
                                .join(TradingAccount, TradingAccount.login == Deal.account_login)
                                .group_by(TradingAccount.currency))).all()
    realized = []
    for i, name in enumerate(cuts):
        profit = swap = commission = Decimal(0)
        for row in rows:
            profit += _usd(row[1 + 3 * i], row[0])
            swap += _usd(row[2 + 3 * i], row[0])
            commission += _usd(row[3 + 3 * i], row[0])
        client_net = profit + swap - commission
        realized.append({"period": name, "profit": f"{profit:.2f}", "swap": f"{swap:.2f}", "commission": f"{commission:.2f}",
                         "client_net": f"{client_net:.2f}", "house_result": f"{-client_net:.2f}"})
    risk = getattr(request.app.state, "risk", None)
    running = Decimal(0)
    winning = losing = 0
    if risk is not None:
        for r in await risk.scan():
            value = _usd(r.state.floating + r.state.swap, r.state.currency)
            running += value
            winning += value > 0
            losing += value < 0
    return {"running": {"clients": f"{running:.2f}", "house": f"{-running:.2f}", "winning_accounts": winning,
                        "losing_accounts": losing, "available": risk is not None},
            "realized": realized}


@router.get("/bridge")
async def bridge(request: Request, limit: int = Query(default=50, ge=1, le=500),
                 _: User = Depends(require_roles(*GLOBAL_READ))) -> dict:
    now = datetime.now(UTC)
    timeout_s = get_settings().bridge_heartbeat_timeout_ms / 1000
    market = getattr(request.app.state, "market", None)
    async with sessionmaker_of(request)() as s:
        sources = (await s.scalars(select(BridgeSource).order_by(BridgeSource.id))).all()
        events = (await s.execute(
            select(BridgeEvent, BridgeSource.name, Instrument.symbol)
            .join(BridgeSource, BridgeSource.id == BridgeEvent.source_id)
            .outerjoin(Instrument, Instrument.id == BridgeEvent.instrument_id)
            .order_by(BridgeEvent.id.desc()).limit(limit))).all()
        symbols = (await s.scalars(select(Instrument.symbol).where(Instrument.is_active.is_(True))
                                   .order_by(Instrument.sort_order, Instrument.symbol))).all()

    def age(t: datetime | None) -> float | None:
        return None if t is None else round((now - t).total_seconds(), 1)

    def health(src: BridgeSource) -> str:
        # the stored status survives a gateway crash: a "CONNECTED" source must also be recent
        if src.status != BridgeStatus.CONNECTED:
            return "DISCONNECTED"
        a = age(src.last_heartbeat_at)
        return "HEALTHY" if a is not None and a <= timeout_s + 2 else "NOT_RESPONDING"

    quotes = []
    for sym in symbols:
        q = market.cache.get(sym) if market is not None else None
        a = market.cache.age_ms(sym) if market is not None else None
        quotes.append({"symbol": sym, "status": "NO_PRICE" if q is None else q.status.value,
                       "bid": None if q is None else str(q.bid), "ask": None if q is None else str(q.ask),
                       "age_ms": a})
    return {
        "feed_connected": bool(market and market.cache.connected),
        "sources": [{"id": x.id, "name": x.name, "health": health(x), "heartbeat_age_s": age(x.last_heartbeat_at),
                     "tick_age_s": age(x.last_tick_at), "last_sequence": x.last_sequence,
                     "terminal": {k: (x.terminal_info or {}).get(k) for k in ("company", "server", "build", "peer")}}
                    for x in sources],
        "quotes": quotes,
        "events": [{"id": e.id, "at": e.created_at.isoformat(), "source": name, "type": e.event_type.value,
                    "symbol": sym, "details": e.details} for e, name, sym in events],
    }


@router.get("/audit")
async def audit_log(request: Request, entity_type: str | None = Query(default=None, max_length=48),
                    entity_id: str | None = Query(default=None, max_length=64),
                    before_id: int | None = Query(default=None, ge=1), limit: int = Query(default=100, ge=1, le=500),
                    _: User = Depends(require_roles(*GLOBAL_READ))) -> list[dict]:
    q = select(AuditLog, User.email).outerjoin(User, User.id == AuditLog.actor_user_id)
    if entity_type:
        q = q.where(AuditLog.entity_type == entity_type)
    if entity_id:
        q = q.where(AuditLog.entity_id == entity_id)
    if before_id:
        q = q.where(AuditLog.id < before_id)
    async with sessionmaker_of(request)() as s:
        rows = (await s.execute(q.order_by(AuditLog.id.desc()).limit(limit))).all()
    return [{"id": a.id, "at": a.created_at.isoformat(), "actor": email or a.actor_type.value, "action": a.action,
             "entity_type": a.entity_type, "entity_id": a.entity_id, "before": a.before, "after": a.after,
             "ip": None if a.ip_address is None else str(a.ip_address)} for a, email in rows]
