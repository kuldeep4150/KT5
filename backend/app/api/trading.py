"""Trading API. Every write is one DB transaction that commits BEFORE the response."""

from __future__ import annotations

from decimal import Decimal

from fastapi import APIRouter, Depends, Query, Request, status
from sqlalchemy import select

from app.api.accounts import _owned
from app.api.deps import current_user, sessionmaker_of, transaction
from app.core.errors import ApiError
from app.engine.service import ExecResult, OrderRequest, TradingEngine
from app.finance.money import q_price
from app.models import Deal, Instrument, Order, Position, User
from app.models.enums import OrderState, PositionStatus
from app.schemas import (
    CloseIn,
    DealOut,
    ExecResultOut,
    ModifyOrderIn,
    OrderIn,
    OrderOut,
    PositionOut,
    StopsIn,
)
from app.services.account_state import compute

router = APIRouter(prefix="/api/v1/accounts/{login}", tags=["trading"])
_ACTIVE = (OrderState.STARTED, OrderState.PLACED)


def _engine(request: Request) -> TradingEngine:
    eng = getattr(request.app.state, "engine", None)
    if eng is None:
        raise ApiError(503, "TRADING_UNAVAILABLE", "trading engine not available")
    return eng


def _px(v: Decimal | None, digits: int) -> Decimal | None:
    """Present prices at the instrument's digits (the DB stores NUMERIC(18, 8))."""
    return None if v is None else q_price(v, digits)


def _vol(v: Decimal) -> Decimal:
    """Lots without the DB's trailing zeros: 0.5000 -> 0.50."""
    return v.quantize(Decimal("0.01")) if v == v.quantize(Decimal("0.01")) else v.normalize()


def _out(r: ExecResult) -> ExecResultOut:
    return ExecResultOut(order_ticket=r.order_ticket, state=r.state, position_ticket=r.position_ticket,
                         deal_ticket=r.deal_ticket, price=_px(r.price, r.digits), volume=_vol(r.volume),
                         slippage_points=r.slippage_points, profit=r.profit, balance=r.balance, replay=r.replay)


async def _check_owner(request: Request, login: int, user: User) -> None:
    async with sessionmaker_of(request)() as s:
        await _owned(s, login, user)  # 404 for missing and for someone else's account


# ------------------------------------------------------------------ orders
@router.post("/orders", response_model=ExecResultOut, status_code=status.HTTP_201_CREATED)
async def place_order(login: int, body: OrderIn, request: Request, user: User = Depends(current_user)) -> ExecResultOut:
    """Market (BUY/SELL) or pending (BUY_LIMIT, SELL_LIMIT, BUY_STOP, SELL_STOP).
    Market: `price` is the price the client saw, enforcing `deviation` points of slippage.
    Pending: `price` is the trigger. Send a fresh `client_request_id` per click to make retries safe."""
    eng = _engine(request)
    await _check_owner(request, login, user)
    req = OrderRequest(symbol=body.symbol, order_type=body.type, volume=body.volume, price=body.price, sl=body.sl,
                       tp=body.tp, deviation_points=body.deviation, time_in_force=body.time_in_force,
                       expiration_at=body.expiration, client_request_id=body.client_request_id,
                       comment=body.comment)
    async with transaction(request) as s:
        r = await eng.submit(s, login=login, req=req)
    return _out(r)


@router.patch("/orders/{ticket}", response_model=OrderOut)
async def modify_order(login: int, ticket: int, body: ModifyOrderIn, request: Request,
                       user: User = Depends(current_user)) -> OrderOut:
    eng = _engine(request)
    await _check_owner(request, login, user)
    async with transaction(request) as s:
        o = await eng.modify_order(s, login=login, ticket=ticket, price=body.price, sl=body.sl, tp=body.tp)
        out = await _order_out(s, o)
    return out


@router.delete("/orders/{ticket}", response_model=OrderOut)
async def cancel_order(login: int, ticket: int, request: Request, user: User = Depends(current_user)) -> OrderOut:
    eng = _engine(request)
    await _check_owner(request, login, user)
    async with transaction(request) as s:
        o = await eng.cancel_order(s, login=login, ticket=ticket)
        out = await _order_out(s, o)
    return out


async def _order_out(s, o: Order) -> OrderOut:
    symbol, d = (await s.execute(select(Instrument.symbol, Instrument.digits)
                                 .where(Instrument.id == o.instrument_id))).one()
    await s.refresh(o)
    return OrderOut(ticket=o.ticket, symbol=symbol, type=o.order_type, action=o.action, state=o.state,
                    reason=o.reason, volume_initial=_vol(o.volume_initial), volume_current=_vol(o.volume_current),
                    price_trigger=_px(o.price_trigger, d), price_requested=_px(o.price_requested, d),
                    price_fill=_px(o.price_fill, d), sl=_px(o.sl, d), tp=_px(o.tp, d),
                    time_in_force=o.time_in_force, expiration_at=o.expiration_at,
                    position_ticket=o.position_ticket, reject_code=o.reject_code, reject_message=o.reject_message,
                    created_at=o.created_at, done_at=o.done_at)


@router.get("/orders", response_model=list[OrderOut])
async def list_orders(login: int, request: Request, active: bool = True, limit: int = Query(default=100, ge=1, le=500),
                      offset: int = Query(default=0, ge=0), user: User = Depends(current_user)) -> list[OrderOut]:
    """active=true: pending orders (terminal's Orders tab). active=false: order history, newest first."""
    async with sessionmaker_of(request)() as s:
        await _owned(s, login, user)
        q = select(Order).where(Order.account_login == login)
        q = q.where(Order.state.in_(_ACTIVE)) if active else q.where(Order.state.not_in(_ACTIVE))
        rows = (await s.scalars(q.order_by(Order.ticket.desc()).limit(limit).offset(offset))).all()
        return [await _order_out(s, o) for o in rows]


@router.post("/orders/check")
async def check_order(login: int, body: OrderIn, request: Request, user: User = Depends(current_user)) -> dict:
    """Order window helper: margin and commission this order would need now, and free margin.
    Places nothing; the real order re-checks everything under lock."""
    eng = _engine(request)
    async with sessionmaker_of(request)() as s:
        await _owned(s, login, user)
        e = await eng.estimate(s, login=login, symbol=body.symbol, order_type=body.type, volume=body.volume,
                               price=body.price)
        digits = await s.scalar(select(Instrument.digits).where(Instrument.symbol == body.symbol))
    c = e.check
    return {"symbol": e.symbol, "price": None if e.price is None else str(_px(e.price, digits or 5)),
            "price_live": e.price_live, "margin": None if c.margin is None else str(c.margin),
            "commission": None if c.commission is None else str(c.commission),
            "free_margin": None if c.free_margin is None else str(c.free_margin), "leverage": c.leverage,
            "free_margin_after": None if c.free_margin is None or c.margin is None
            else str(c.free_margin - c.margin - (c.commission or 0)),
            "ok": c.error is None, "error": None if c.error is None else c.error[0],
            "message": None if c.error is None else c.error[1]}


# ------------------------------------------------------------------ positions
@router.get("/positions", response_model=list[PositionOut])
async def list_positions(login: int, request: Request, user: User = Depends(current_user)) -> list[PositionOut]:
    """Open positions with current price and floating profit (account's group pricing)."""
    market = getattr(request.app.state, "market", None)
    async with sessionmaker_of(request)() as s:
        acct, group = await _owned(s, login, user)
        rows = (await s.execute(select(Position, Instrument.symbol, Instrument.digits)
                                .join(Instrument, Instrument.id == Position.instrument_id)
                                .where(Position.account_login == login, Position.status == PositionStatus.OPEN)
                                .order_by(Position.ticket))).all()
        values = {}
        if market is not None and (market.display_rates or market.rates) is not None:
            gid = market.pricing().group_id(group)

            def quote(symbol: str):
                q = market.prices.display(gid, symbol) if gid is not None else None
                return None if q is None else (q.bid, q.ask)

            st = await compute(s, acct, quote, market.display_rates or market.rates)
            values = {v.ticket: v for v in st.positions}
    return [PositionOut(ticket=p.ticket, symbol=sym, side=p.side, volume=_vol(p.volume),
                        price_open=_px(p.price_open, d), sl=_px(p.sl, d), tp=_px(p.tp, d), margin=p.margin,
                        commission=p.commission, swap=p.swap, opened_at=p.opened_at,
                        price_current=_px(values[p.ticket].price_current, d) if p.ticket in values else None,
                        profit=values[p.ticket].profit if p.ticket in values else None)
            for p, sym, d in rows]


@router.patch("/positions/{ticket}", response_model=PositionOut)
async def modify_position(login: int, ticket: int, body: StopsIn, request: Request,
                          user: User = Depends(current_user)) -> PositionOut:
    eng = _engine(request)
    await _check_owner(request, login, user)
    async with transaction(request) as s:
        p = await eng.modify_position(s, login=login, ticket=ticket, sl=body.sl, tp=body.tp)
        symbol, d = (await s.execute(select(Instrument.symbol, Instrument.digits)
                                     .where(Instrument.id == p.instrument_id))).one()
        out = PositionOut(ticket=p.ticket, symbol=symbol, side=p.side, volume=_vol(p.volume),
                          price_open=_px(p.price_open, d), sl=_px(p.sl, d), tp=_px(p.tp, d), margin=p.margin,
                          commission=p.commission, swap=p.swap,
                          opened_at=p.opened_at, price_current=None, profit=None)
    return out


@router.post("/positions/{ticket}/close", response_model=ExecResultOut)
async def close_position(login: int, ticket: int, body: CloseIn, request: Request,
                         user: User = Depends(current_user)) -> ExecResultOut:
    """Close a specific ticket (hedging: never netted). `volume` < position volume = partial close."""
    eng = _engine(request)
    await _check_owner(request, login, user)
    async with transaction(request) as s:
        r = await eng.close(s, login=login, ticket=ticket, volume=body.volume, price=body.price,
                            deviation_points=body.deviation, client_request_id=body.client_request_id)
    return _out(r)


# ------------------------------------------------------------------ history
@router.get("/deals", response_model=list[DealOut])
async def list_deals(login: int, request: Request, limit: int = Query(default=100, ge=1, le=500),
                     offset: int = Query(default=0, ge=0), user: User = Depends(current_user)) -> list[DealOut]:
    """Executions, newest first (terminal's History tab)."""
    async with sessionmaker_of(request)() as s:
        await _owned(s, login, user)
        rows = (await s.execute(select(Deal, Instrument.symbol, Instrument.digits)
                                .join(Instrument, Instrument.id == Deal.instrument_id)
                                .where(Deal.account_login == login).order_by(Deal.ticket.desc())
                                .limit(limit).offset(offset))).all()
    return [DealOut(ticket=d.ticket, order_ticket=d.order_ticket, position_ticket=d.position_ticket, symbol=sym,
                    side=d.side, entry=d.entry, reason=d.reason, volume=_vol(d.volume), price=_px(d.price, dg),
                    price_requested=_px(d.price_requested, dg), slippage_points=d.slippage_points, profit=d.profit,
                    commission=d.commission, swap=d.swap, executed_at=d.executed_at) for d, sym, dg in rows]
