"""Price alerts and the notification list. Read and write only the signed-in user's own rows."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

from fastapi import APIRouter, Depends, Request, Response, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import delete, func, select

from app.api.accounts import _owned
from app.api.deps import current_user, sessionmaker_of, transaction
from app.core.errors import ApiError
from app.finance.money import q_price
from app.models import (
    Deal,
    DepositRequest,
    Instrument,
    Order,
    PriceAlert,
    RiskEvent,
    TradingAccount,
    User,
    WithdrawalRequest,
)
from app.models.enums import (
    AlertDirection,
    AlertStatus,
    DealEntry,
    DepositStatus,
    OrderState,
    OrderType,
    RiskEventType,
    TradeReason,
    WithdrawalStatus,
)

router = APIRouter(prefix="/api/v1", tags=["alerts"])
MAX_ACTIVE = 50
FEED = 50
FEED_DAYS = 30
_PENDING = (OrderType.BUY_LIMIT, OrderType.SELL_LIMIT, OrderType.BUY_STOP, OrderType.SELL_STOP)


class AlertIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    symbol: str = Field(min_length=1, max_length=32)
    price: Decimal = Field(gt=0, max_digits=18, decimal_places=8)
    note: str | None = Field(default=None, max_length=120)
    login: int | None = None  # watch the prices of this account; otherwise the public ones


class AlertOut(BaseModel):
    id: int
    symbol: str
    direction: AlertDirection
    price: Decimal
    note: str | None
    status: AlertStatus
    created_at: datetime
    triggered_at: datetime | None
    triggered_price: Decimal | None


class NoticeOut(BaseModel):
    id: str  # stable, so the client can tell old from new
    kind: str  # ALERT | FILL | CLOSE | ORDER | RISK | FUNDS
    at: datetime
    title: str
    text: str
    symbol: str | None = None
    login: int | None = None


def _out(a: PriceAlert, symbol: str, digits: int) -> AlertOut:
    return AlertOut(id=a.id, symbol=symbol, direction=a.direction, price=q_price(a.price, digits), note=a.note,
                    status=a.status, created_at=a.created_at, triggered_at=a.triggered_at,
                    triggered_price=None if a.triggered_price is None else q_price(a.triggered_price, digits))


@router.get("/alerts", response_model=list[AlertOut])
async def list_alerts(request: Request, user: User = Depends(current_user)) -> list[AlertOut]:
    """Newest first: every active alert, and the latest reached ones."""
    q = (select(PriceAlert, Instrument.symbol, Instrument.digits)
         .join(Instrument, Instrument.id == PriceAlert.instrument_id).where(PriceAlert.user_id == user.id)
         .order_by(PriceAlert.id.desc()))
    async with sessionmaker_of(request)() as s:
        active = (await s.execute(q.where(PriceAlert.status == AlertStatus.ACTIVE))).all()
        reached = (await s.execute(q.where(PriceAlert.status == AlertStatus.TRIGGERED).limit(100))).all()
    return [_out(*row) for row in [*active, *reached]]


@router.post("/alerts", response_model=AlertOut, status_code=status.HTTP_201_CREATED)
async def create_alert(body: AlertIn, request: Request, user: User = Depends(current_user)) -> AlertOut:
    """The direction follows from where the price is now: above it, or below it."""
    market = getattr(request.app.state, "market", None)
    if market is None:
        raise ApiError(503, "MARKET_UNAVAILABLE", "market data not available")
    async with transaction(request) as s:
        if body.login is None:
            group_id = market.group_id()
        else:
            group_id = (await _owned(s, body.login, user))[0].group_id
        sp = market.pricing().get(group_id, body.symbol)
        if sp is None:
            raise ApiError(404, "UNKNOWN_SYMBOL", f"unknown symbol {body.symbol}")
        price = q_price(body.price, sp.digits)
        if price != body.price:
            raise ApiError(422, "INVALID_PRICE", f"{body.symbol} prices have {sp.digits} decimal places")
        now = market.prices.executable(group_id, body.symbol, closing=True)
        if not now.ok:
            raise ApiError(409, "PRICE_UNAVAILABLE", "there is no live price at the moment; try again shortly")
        if price == now.quote.bid:
            raise ApiError(409, "ALREADY_THERE", "the price is there now; choose a higher or lower price")
        # lock the user's row so two requests together can't pass the limit
        await s.execute(select(User.id).where(User.id == user.id).with_for_update())
        count = await s.scalar(select(func.count()).select_from(PriceAlert).where(
            PriceAlert.user_id == user.id, PriceAlert.status == AlertStatus.ACTIVE))
        if count >= MAX_ACTIVE:
            raise ApiError(409, "TOO_MANY_ALERTS", f"at most {MAX_ACTIVE} active alerts")
        alert = PriceAlert(user_id=user.id, instrument_id=sp.instrument_id, group_id=group_id, price=price,
                           direction=AlertDirection.ABOVE if price > now.quote.bid else AlertDirection.BELOW,
                           note=(body.note or "").strip() or None, status=AlertStatus.ACTIVE)
        s.add(alert)
        await s.flush()
        await s.refresh(alert)
        out = _out(alert, body.symbol, sp.digits)
    return out


@router.delete("/alerts/{alert_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_alert(alert_id: int, request: Request, user: User = Depends(current_user)) -> Response:
    async with transaction(request) as s:
        result = await s.execute(delete(PriceAlert).where(PriceAlert.id == alert_id, PriceAlert.user_id == user.id))
        if not result.rowcount:  # someone else's looks exactly like a missing one
            raise ApiError(404, "ALERT_NOT_FOUND", "no such alert")
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/notifications", response_model=list[NoticeOut])
async def notifications(request: Request, user: User = Depends(current_user)) -> list[NoticeOut]:
    """What happened without the user pressing a button, newest first: reached alerts, filled,
    expired and rejected pending orders, closes by SL, TP, stop-out or an administrator,
    margin calls and decided deposits. Worked out from the records themselves; nothing extra is stored."""
    since = datetime.now(UTC) - timedelta(days=FEED_DAYS)
    out: list[NoticeOut] = []

    def px(v: Decimal, digits: int) -> str:
        return str(q_price(v, digits))

    def lots(v: Decimal) -> str:
        return str(v.quantize(Decimal("0.01")) if v == v.quantize(Decimal("0.01")) else v.normalize())

    async with sessionmaker_of(request)() as s:
        mine = select(TradingAccount.login).where(TradingAccount.user_id == user.id)

        rows = await s.execute(
            select(PriceAlert, Instrument.symbol, Instrument.digits)
            .join(Instrument, Instrument.id == PriceAlert.instrument_id)
            .where(PriceAlert.user_id == user.id, PriceAlert.status == AlertStatus.TRIGGERED,
                   PriceAlert.triggered_at >= since)
            .order_by(PriceAlert.triggered_at.desc()).limit(FEED))
        for a, symbol, d in rows:
            way = "rose to" if a.direction == AlertDirection.ABOVE else "fell to"
            note = f" {a.note}" if a.note else ""
            out.append(NoticeOut(id=f"alert:{a.id}", kind="ALERT", at=a.triggered_at, symbol=symbol,
                                 title=f"{symbol} reached {px(a.price, d)}",
                                 text=f"The price {way} {px(a.triggered_price, d)}.{note}"))

        rows = await s.execute(
            select(Deal, Order.order_type, Instrument.symbol, Instrument.digits, TradingAccount.currency)
            .join(Order, Order.ticket == Deal.order_ticket).join(Instrument, Instrument.id == Deal.instrument_id)
            .join(TradingAccount, TradingAccount.login == Deal.account_login)
            .where(Deal.account_login.in_(mine), Deal.executed_at >= since,
                   ((Deal.entry == DealEntry.IN) & Order.order_type.in_(_PENDING))
                   | ((Deal.entry == DealEntry.OUT)
                      & Deal.reason.in_((TradeReason.SL, TradeReason.TP, TradeReason.STOP_OUT, TradeReason.ADMIN))))
            .order_by(Deal.ticket.desc()).limit(FEED))
        why = {TradeReason.SL: "Stop loss", TradeReason.TP: "Take profit", TradeReason.STOP_OUT: "Stop-out",
               TradeReason.ADMIN: "Closed by an administrator"}
        for deal, otype, symbol, d, currency in rows:
            trade = f"{deal.side.value} {lots(deal.volume)} {symbol} at {px(deal.price, d)}"
            if deal.entry == DealEntry.IN:
                kind, title, text = "FILL", f"{otype.value.replace('_', ' ').capitalize()} filled", f"{trade}."
            else:
                kind, title = "CLOSE", f"{why[deal.reason]}: position #{deal.position_ticket}"
                text = f"{trade}, profit {deal.profit:.2f} {currency.value}."
            out.append(NoticeOut(id=f"deal:{deal.ticket}", kind=kind, at=deal.executed_at, title=title, text=text,
                                 symbol=symbol, login=deal.account_login))

        rows = await s.execute(
            select(Order, Instrument.symbol).join(Instrument, Instrument.id == Order.instrument_id)
            .where(Order.account_login.in_(mine), Order.order_type.in_(_PENDING), Order.done_at >= since,
                   Order.state.in_((OrderState.REJECTED, OrderState.EXPIRED)))
            .order_by(Order.done_at.desc()).limit(FEED))
        for o, symbol in rows:
            done = "expired" if o.state == OrderState.EXPIRED else "was rejected"
            out.append(NoticeOut(id=f"order:{o.ticket}", kind="ORDER", at=o.done_at, symbol=symbol,
                                 login=o.account_login, title=f"Pending order #{o.ticket} {done}",
                                 text=f"{o.order_type.value.replace('_', ' ')} {lots(o.volume_initial)} {symbol}."
                                      + (f" {o.reject_message}" if o.reject_message else "")))

        rows = await s.scalars(
            select(RiskEvent).where(RiskEvent.account_login.in_(mine), RiskEvent.created_at >= since,
                                    RiskEvent.event_type == RiskEventType.MARGIN_CALL)
            .order_by(RiskEvent.id.desc()).limit(FEED))
        for r in rows:
            level = "" if r.margin_level is None else f" Margin level {r.margin_level:.2f}%."
            out.append(NoticeOut(id=f"risk:{r.id}", kind="RISK", at=r.created_at, login=r.account_login,
                                 title=f"Margin call on account {r.account_login}",
                                 text=f"Add funds or reduce open positions.{level}"))

        rows = await s.scalars(
            select(DepositRequest).where(DepositRequest.user_id == user.id, DepositRequest.decided_at >= since)
            .order_by(DepositRequest.decided_at.desc()).limit(FEED))
        for d in rows:
            ok = d.status == DepositStatus.APPROVED
            out.append(NoticeOut(
                id=f"usdt:{d.id}", kind="FUNDS", at=d.decided_at, login=d.account_login,
                title=f"Deposit of {d.amount_credited if ok else d.amount_claimed} USDT "
                      f"{'added' if ok else 'rejected'}",
                text=f"{d.network.value} deposit to account {d.account_login}." + ("" if ok else f" {d.comment}")))

        rows = await s.scalars(
            select(WithdrawalRequest).where(WithdrawalRequest.user_id == user.id,
                                            WithdrawalRequest.decided_at >= since)
            .order_by(WithdrawalRequest.decided_at.desc()).limit(FEED))
        for w in rows:
            ok = w.status == WithdrawalStatus.PAID
            out.append(NoticeOut(
                id=f"usdtw:{w.id}", kind="FUNDS", at=w.decided_at, login=w.account_login,
                title=f"Withdrawal of {w.amount} USDT {'paid' if ok else 'rejected'}",
                text=f"{w.network.value}, account {w.account_login}."
                     + ("" if ok else f" The amount is back in your account. {w.comment}")))
    return sorted(out, key=lambda n: n.at, reverse=True)[:FEED]
