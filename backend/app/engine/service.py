"""B-book execution engine, hedging mode (docs/trading-engine.md).

Execution model
* Market orders fill server-side at the CURRENT executable, group-priced quote
  (PriceService.executable): BUY at ask, SELL at bid; closing a BUY at bid, a SELL
  at ask. A triggered SL/TP or pending order fills at its SET price, even if the
  market has moved past it (the company carries the difference; the quote that
  reached it is stored on the deal).
* Each request is ONE transaction: the caller commits, and only then is the result
  returned to the client. Nothing is confirmed before the commit.
* Lock order is always: trading account row -> position/order row. Client actions,
  the SL/TP/pending worker and (Phase G) stop-out therefore serialize per account
  and can't double-close a position or deadlock each other.
* Hedging: every fill opens a NEW position ticket; closes target one ticket; nothing
  is ever netted.
* Rejections after the request is accepted are RECORDED (order state REJECTED with
  reject_code) and committed, so the client's order history shows them.
* Money moves only through the ledger (commission on IN deals, realized
  profit and swap on OUT deals), in the same transaction.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime, time, timedelta
from decimal import Decimal

from sqlalchemy import case, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import ApiError
from app.engine.rules import (
    check_pending_price,
    check_stops,
    on_grid,
    pending_triggered,
    side_of,
    slippage_points,
    stop_hit,
    within_freeze,
)
from app.finance.calc import (
    InstrumentSpec,
    LeverageTierRule,
    account_state,
    close_price,
    commission,
    effective_leverage,
    margin_required,
    notional_usd,
    open_price,
    profit_in_account_ccy,
    validate_volume,
)
from app.finance.fx import RateSource, rate
from app.finance.money import ZERO, q_money, q_price
from app.market.prices import PriceRejection, PriceService
from app.market.pricing import PricedQuote
from app.models import (
    AccountGroup,
    Deal,
    ExposureLimit,
    GroupSymbol,
    Instrument,
    InstrumentSession,
    LeverageTier,
    Order,
    Position,
    PositionEvent,
    TradingAccount,
    User,
)
from app.models.enums import (
    AccountStatus,
    DealEntry,
    OrderAction,
    OrderState,
    OrderTimeInForce,
    OrderType,
    PositionEventType,
    PositionStatus,
    Side,
    SymbolTradeMode,
    TradeReason,
    UserStatus,
)
from app.risk.policy import LimitRule, SessionWindow, applicable_limit, check_limits, market_open
from app.services import ledger
from app.services import wallet as wallets
from app.services.account_state import open_positions, spec_of

log = logging.getLogger(__name__)

PENDING = frozenset({OrderType.BUY_LIMIT, OrderType.SELL_LIMIT, OrderType.BUY_STOP, OrderType.SELL_STOP})
SYSTEM_REASONS = frozenset({TradeReason.SL, TradeReason.TP, TradeReason.STOP_OUT, TradeReason.EXPIRATION,
                            TradeReason.ADMIN})
_PRICE_ERRORS = {
    PriceRejection.UNKNOWN_SYMBOL: ("SYMBOL_DISABLED", "symbol not available for this account"),
    PriceRejection.SYMBOL_DISABLED: ("SYMBOL_DISABLED", "symbol not available for this account"),
    PriceRejection.NO_PRICE: ("PRICE_STALE", "no price yet"),
    PriceRejection.PRICE_STALE: ("PRICE_STALE", "no live price (market closed or feed stale)"),
    PriceRejection.PRICE_SUSPECT: ("PRICE_SUSPECT", "price is being verified; try again shortly"),
    PriceRejection.PRICING_ERROR: ("PRICING_ERROR", "symbol can't be priced right now"),
}


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _ts(ms: int) -> datetime:
    return datetime.fromtimestamp(ms / 1000, tz=UTC)


# the level's time is the database's, a quote's arrival this process's: allow their clocks to differ
SEEN_MARGIN = timedelta(seconds=1)

@dataclass(frozen=True, slots=True)
class OrderRequest:
    symbol: str
    order_type: OrderType
    volume: Decimal
    price: Decimal | None = None  # market: the price the client saw (deviation check); pending: trigger
    sl: Decimal | None = None
    tp: Decimal | None = None
    deviation_points: int | None = None  # market only; default instrument.max_deviation_points
    time_in_force: OrderTimeInForce = OrderTimeInForce.GTC
    expiration_at: datetime | None = None
    client_request_id: str | None = None
    comment: str | None = None


@dataclass(frozen=True, slots=True)
class ExecResult:
    order_ticket: int
    state: OrderState
    position_ticket: int | None
    deal_ticket: int | None
    price: Decimal | None
    volume: Decimal
    slippage_points: Decimal | None
    profit: Decimal | None
    balance: Decimal
    digits: int = 5  # instrument digits, for presenting prices
    replay: bool = False


@dataclass(frozen=True, slots=True)
class MarginCheck:
    margin: Decimal | None = None
    commission: Decimal | None = None
    free_margin: Decimal | None = None  # before this order
    leverage: int | None = None
    error: tuple[str, str] | None = None  # (code, message) if the order would be refused


@dataclass(frozen=True, slots=True)
class Estimate:
    symbol: str
    price: Decimal | None  # the fill price right now (market) or the trigger (pending)
    price_live: bool
    check: MarginCheck


@dataclass
class _Ctx:
    acct: TradingAccount
    group: AccountGroup
    inst: Instrument
    spec: InstrumentSpec
    gsym: GroupSymbol | None
    gid: int | None
    owner_status: UserStatus

    @property
    def point(self) -> Decimal:
        return Decimal(1).scaleb(-self.inst.digits)

    @property
    def stops(self) -> Decimal:
        return self.point * self.inst.stops_level_points

    @property
    def freeze(self) -> Decimal:
        return self.point * self.inst.freeze_level_points

    @property
    def commission_per_lot(self) -> Decimal:
        """Per lot opened: the symbol's own setting, else the account's, else the group's."""
        if self.gsym is not None and self.gsym.commission_per_lot is not None:
            return self.gsym.commission_per_lot
        if self.acct.commission_per_lot is not None:
            return self.acct.commission_per_lot
        return self.group.commission_per_lot


class TradingEngine:
    def __init__(self, prices: PriceService, rates: RateSource, display_rates: RateSource | None = None,
                 clock: Callable[[], datetime] = _utc_now) -> None:
        self.prices = prices
        self.rates = rates  # live quotes only: margin and realized P&L
        self.display_rates = display_rates or rates  # last known: valuing OTHER open positions
        self.clock = clock

    # ================================================================ context
    async def _ctx(self, s: AsyncSession, login: int, *, symbol: str | None = None,
                   instrument_id: int | None = None, lock: bool = True) -> _Ctx:
        if lock:
            acct = await ledger.lock_account(s, login)  # every request starts with the account lock
        else:  # read-only (estimates): never blocks trading on the account
            acct = await s.get(TradingAccount, login)
            if acct is None:
                raise ApiError(404, "ACCOUNT_NOT_FOUND", "no such account")
        group = await s.get(AccountGroup, acct.group_id)
        query = select(Instrument).where(Instrument.symbol == symbol if symbol is not None
                                         else Instrument.id == instrument_id)
        if lock:
            # Shared by all trading; excludes a change of contract size or deactivation (they lock the
            # row FOR UPDATE) from slipping between reading the symbol and booking against it.
            query = query.with_for_update(read=True, key_share=True).execution_options(populate_existing=True)
        inst = await s.scalar(query)
        if group is None or inst is None or not inst.is_active:
            raise ApiError(404, "UNKNOWN_SYMBOL", f"unknown symbol {symbol or instrument_id}")
        gsym = await s.get(GroupSymbol, (group.id, inst.id))
        owner_status = await s.scalar(select(User.status).where(User.id == acct.user_id))
        spec = spec_of(inst, group.lot_multiplier)
        gid = self.prices.pricing().group_id(group.name)
        return _Ctx(acct, group, inst, spec, gsym, gid, owner_status)

    def _quote(self, ctx: _Ctx, *, closing: bool = False) -> PricedQuote:
        """closing=True: closes, SL/TP and stop edits still work on a symbol disabled for the group
        (otherwise its open positions would be stranded, with SL/TP never firing)."""
        if ctx.gid is None or (not closing and ctx.gsym is not None and not ctx.gsym.enabled):
            raise ApiError(409, "SYMBOL_DISABLED", "symbol not available for this account")
        r = self.prices.executable(ctx.gid, ctx.inst.symbol, closing=closing)
        if not r.ok:
            code, msg = _PRICE_ERRORS[r.rejection]  # type: ignore[index]
            raise ApiError(409, code, msg)
        return r.quote  # type: ignore[return-value]

    @staticmethod
    def _client_may_trade(ctx: _Ctx) -> tuple[str, str] | None:
        a = ctx.acct
        if ctx.owner_status != UserStatus.ACTIVE:  # a suspended client's pending orders must not fill
            return "ACCOUNT_DISABLED", f"user is {ctx.owner_status.value.lower()}"
        if a.status != AccountStatus.ACTIVE:
            return "ACCOUNT_DISABLED", f"account is {a.status.value.lower()}"
        if not a.trade_allowed or not ctx.group.is_active:
            return "TRADE_DISABLED", "trading is disabled for this account"
        return None

    # ================================================================ order rows
    def _new_order(self, ctx: _Ctx, *, order_type: OrderType, action: OrderAction, volume: Decimal,
                   reason: TradeReason, req: OrderRequest | None = None, position_ticket: int | None = None,
                   price_requested: Decimal | None = None) -> Order:
        pending = order_type in PENDING
        return Order(
            account_login=ctx.acct.login, instrument_id=ctx.inst.id, order_type=order_type, action=action,
            state=OrderState.STARTED, reason=reason,
            time_in_force=req.time_in_force if req and pending else OrderTimeInForce.GTC,
            expiration_at=req.expiration_at if req and pending else None,
            volume_initial=volume, volume_current=volume,
            price_trigger=req.price if req and pending else None,
            price_requested=price_requested, deviation_points=req.deviation_points if req else None,
            sl=req.sl if req else None, tp=req.tp if req else None, position_ticket=position_ticket,
            client_request_id=req.client_request_id if req else None,
            comment=req.comment if req else None,
        )

    def _fail(self, order: Order, code: str, msg: str, status: int = 409) -> ApiError:
        """Mark the (already inserted) order REJECTED; the error commits that record."""
        order.state = OrderState.REJECTED
        order.reject_code, order.reject_message = code, msg[:255]
        order.done_at = self.clock()
        return ApiError(status, code, msg, commit=True)

    async def _replay(self, s: AsyncSession, ctx: _Ctx, key: str | None,
                      matches: Callable[[Order], bool]) -> ExecResult | None:
        if key is None:
            return None
        o = await s.scalar(select(Order).where(Order.account_login == ctx.acct.login, Order.client_request_id == key))
        if o is None:
            return None
        if not matches(o):
            raise ApiError(409, "IDEMPOTENCY_CONFLICT", "client_request_id was already used for a different order")
        if o.state == OrderState.REJECTED:
            raise ApiError(409, o.reject_code or "REJECTED", o.reject_message or "order was rejected")
        return await self._result_of(s, ctx.acct, o, replay=True)

    async def _result_of(self, s: AsyncSession, acct: TradingAccount, o: Order, *, replay: bool = False,
                         profit: Decimal | None = None) -> ExecResult:
        deal = await s.scalar(select(Deal).where(Deal.order_ticket == o.ticket))
        digits = await s.scalar(select(Instrument.digits).where(Instrument.id == o.instrument_id))
        await s.refresh(acct, ["balance"])
        return ExecResult(order_ticket=o.ticket, state=o.state,
                          position_ticket=deal.position_ticket if deal else o.position_ticket,
                          deal_ticket=deal.ticket if deal else None, price=deal.price if deal else o.price_trigger,
                          volume=o.volume_initial, slippage_points=deal.slippage_points if deal else None,
                          profit=deal.profit if deal and profit is None else profit, balance=acct.balance,
                          digits=digits if digits is not None else 5, replay=replay)

    async def _next_deal_ticket(self, s: AsyncSession) -> int:
        # Deals are immutable: allocate the ticket first so the journal entry can
        # reference DEAL:<ticket> and the deal row can carry journal_entry_id.
        return int((await s.execute(text("SELECT nextval(pg_get_serial_sequence('deals', 'ticket'))"))).scalar())

    def _event(self, s: AsyncSession, pos: Position, kind: PositionEventType, reason: TradeReason,
               deal_ticket: int | None = None, old: dict | None = None, new: dict | None = None) -> None:
        def j(d: dict | None) -> dict | None:
            return None if d is None else {k: None if v is None else str(v) for k, v in d.items()}

        s.add(PositionEvent(position_ticket=pos.ticket, event_type=kind, deal_ticket=deal_ticket,
                            old_values=j(old), new_values=j(new), reason=reason))

    # ================================================================ exposure / sessions
    async def _check_exposure(self, s: AsyncSession, ctx: _Ctx, side: Side, volume: Decimal) -> str | None:
        rows = (await s.scalars(select(ExposureLimit).where(
            ExposureLimit.is_active.is_(True),
            (ExposureLimit.group_id == ctx.group.id) | ExposureLimit.group_id.is_(None),
            (ExposureLimit.instrument_id == ctx.inst.id) | ExposureLimit.instrument_id.is_(None)))).all()
        rule = applicable_limit([LimitRule(r.group_id, r.instrument_id, r.max_position_lots,
                                           r.max_account_gross_lots, r.max_open_positions, r.max_house_net_lots)
                                 for r in rows], ctx.group.id, ctx.inst.id)
        if rule is None:
            return None
        mine = (await s.execute(select(func.count(), func.coalesce(func.sum(
            case((Position.instrument_id == ctx.inst.id, Position.volume), else_=0)), 0)).where(
            Position.account_login == ctx.acct.login, Position.status == PositionStatus.OPEN))).one()
        net = None  # the house limit spans account types, so it counts STANDARD lots
        if rule.max_house_net_lots is not None:
            # Serialize opens on this instrument across ALL accounts while the house limit is checked:
            # otherwise two clients could each pass the check concurrently and jointly breach it.
            # (Taken after the account lock; nothing holding it ever waits for an account lock.)
            await s.execute(text("SELECT pg_advisory_xact_lock(4205, :i)"), {"i": ctx.inst.id})
            signed = case((Position.side == Side.BUY, Position.volume), else_=-Position.volume)
            q = (select(func.coalesce(func.sum(signed * AccountGroup.lot_multiplier), 0))
                 .select_from(Position)
                 .join(TradingAccount, TradingAccount.login == Position.account_login)
                 .join(AccountGroup, AccountGroup.id == TradingAccount.group_id)
                 .where(Position.instrument_id == ctx.inst.id, Position.status == PositionStatus.OPEN))
            if rule.group_id is not None:
                q = q.where(TradingAccount.group_id == rule.group_id)
            net = Decimal(await s.scalar(q))
        return check_limits(rule, side=side, volume=volume, account_lots_on_instrument=Decimal(mine[1]),
                            account_open_positions=int(mine[0]), house_client_net_lots=net,
                            lot_multiplier=ctx.group.lot_multiplier)

    async def _market_open(self, s: AsyncSession, ctx: _Ctx) -> bool:
        rows = (await s.scalars(select(InstrumentSession).where(InstrumentSession.instrument_id == ctx.inst.id))).all()
        return market_open([SessionWindow(r.day_of_week, r.open_time, r.close_time) for r in rows], self.clock())

    # ================================================================ margin
    async def _check_margin(self, s: AsyncSession, ctx: _Ctx, side: Side, volume: Decimal,
                            price: Decimal) -> MarginCheck:
        """Margin and commission for a new position, and whether free margin covers them."""
        acct = ctx.acct
        others = await open_positions(s, acct.login)
        same_lots = sum((p.volume for p, sp in others if sp.instrument_id == ctx.inst.id), ZERO)
        notional = notional_usd(ctx.spec, same_lots + volume, price, self.rates)
        if notional is None:
            return MarginCheck(error=("CONVERSION_UNAVAILABLE", "no live rate to value this order"))
        tiers = [LeverageTierRule(t.instrument_id, t.notional_from_usd, t.max_leverage) for t in
                 (await s.scalars(select(LeverageTier).where(LeverageTier.group_id == ctx.group.id))).all()]
        lev = effective_leverage(acct.leverage, tiers, ctx.inst.id, notional)
        margin = margin_required(ctx.spec, volume, price, lev, acct.currency.value, self.rates)
        if margin is None:
            return MarginCheck(error=("CONVERSION_UNAVAILABLE", "no live rate for the margin currency"))
        fee = commission(ctx.commission_per_lot, volume)

        def last_known(symbol: str) -> tuple[Decimal, Decimal] | None:
            q = self.prices.display(ctx.gid, symbol) if ctx.gid is not None else None
            return None if q is None else (q.bid, q.ask)

        st = account_state(currency=acct.currency.value, balance=acct.balance, credit=acct.credit,
                           positions=((p, sp, last_known(p.symbol)) for p, sp in others), rates=self.display_rates)
        if not st.complete:
            return MarginCheck(margin, fee, leverage=lev,
                               error=("PRICE_UNAVAILABLE", f"can't value open positions: {', '.join(st.unpriced)}"))
        free = q_money(st.free_margin)
        if st.free_margin - margin - fee < 0:
            return MarginCheck(margin, fee, free, lev, error=(
                "NOT_ENOUGH_MONEY", f"needs {margin} margin + {fee} commission, free margin is {free}"))
        return MarginCheck(margin, fee, free, lev)

    # ================================================================ fills
    async def _fill_open(self, s: AsyncSession, ctx: _Ctx, order: Order, side: Side, volume: Decimal,
                         q: PricedQuote, reason: TradeReason, sl: Decimal | None, tp: Decimal | None,
                         requested: Decimal | None, at_price: Decimal | None = None) -> ExecResult:
        now = self.clock()
        # `at_price`: a pending order's own price (guaranteed); otherwise the market
        price = open_price(side, q.bid, q.ask) if at_price is None else at_price
        if (breach := await self._check_exposure(s, ctx, side, volume)) is not None:
            raise self._fail(order, "EXPOSURE_LIMIT", breach)
        checked = await self._check_margin(s, ctx, side, volume, price)
        if checked.error is not None and checked.error[0] == "NOT_ENOUGH_MONEY" and checked.margin is not None:
            # the wallet is the client's one balance: bring in what this trade is short of, then check again
            short = checked.margin + (checked.commission or ZERO) - (checked.free_margin or ZERO)
            if await wallets.auto_fund(s, ctx.acct, short, key=f"auto-fund:{order.ticket}"):
                await s.refresh(ctx.acct, ["balance", "credit"])
                checked = await self._check_margin(s, ctx, side, volume, price)
        if checked.error is not None:
            raise self._fail(order, *checked.error)
        margin, fee = checked.margin, checked.commission
        slip = slippage_points(side, requested, price, ctx.inst.digits) if requested is not None else None

        pos = Position(account_login=ctx.acct.login, instrument_id=ctx.inst.id, side=side,
                       status=PositionStatus.OPEN, volume_initial=volume, volume=volume, price_open=price, sl=sl,
                       tp=tp, margin=margin, commission=fee, opening_order_ticket=order.ticket, opened_at=now,
                       comment=order.comment)
        s.add(pos)
        await s.flush()
        deal_ticket = await self._next_deal_ticket(s)
        booked = await ledger.post_trade_result(s, login=ctx.acct.login, deal_ticket=deal_ticket, profit=ZERO,
                                                commission=fee)
        s.add(Deal(ticket=deal_ticket, order_ticket=order.ticket, position_ticket=pos.ticket,
                   account_login=ctx.acct.login, instrument_id=ctx.inst.id, side=side, entry=DealEntry.IN,
                   reason=reason, volume=volume, price=price, price_requested=requested, slippage_points=slip,
                   quote_bid=q.bid, quote_ask=q.ask, quote_sequence=q.sequence, quote_source_ts=_ts(q.source_ts_ms),
                   profit=ZERO, commission=fee, swap=ZERO, journal_entry_id=booked.entry_id if booked else None,
                   executed_at=now))
        order.state, order.volume_current, order.price_fill, order.done_at = OrderState.FILLED, ZERO, price, now
        self._event(s, pos, PositionEventType.OPENED, reason, deal_ticket,
                    new={"volume": volume, "price_open": price, "sl": sl, "tp": tp, "margin": margin})
        await s.flush()
        return await self._result_of(s, ctx.acct, order)

    async def _fill_close(self, s: AsyncSession, ctx: _Ctx, order: Order, pos: Position, volume: Decimal,
                          q: PricedQuote, reason: TradeReason, requested: Decimal | None) -> ExecResult:
        now = self.clock()
        acct_ccy = ctx.acct.currency.value
        # A stop-loss or take-profit closes at the level the client set (guaranteed); `q` only
        # shows that it was reached. Everything else closes at the market.
        guaranteed = reason in (TradeReason.SL, TradeReason.TP) and requested is not None
        price = requested if guaranteed else close_price(pos.side, q.bid, q.ask)
        profit = profit_in_account_ccy(pos.side, volume, ctx.spec, pos.price_open, price, acct_ccy, self.rates)
        conv = rate(self.rates, ctx.spec.profit_currency, acct_ccy)
        if profit is None or conv is None:
            raise self._fail(order, "CONVERSION_UNAVAILABLE", "no live rate to book this profit")
        before = pos.volume
        remaining = before - volume
        swap_part = q_money(pos.swap * volume / before)
        fee = ZERO  # commission is charged once, when the position opens
        closing_side = Side.SELL if pos.side == Side.BUY else Side.BUY
        slip = slippage_points(closing_side, requested, price, ctx.inst.digits) if requested is not None else None

        deal_ticket = await self._next_deal_ticket(s)
        booked = await ledger.post_trade_result(s, login=ctx.acct.login, deal_ticket=deal_ticket, profit=profit,
                                                commission=fee, swap=swap_part)
        s.add(Deal(ticket=deal_ticket, order_ticket=order.ticket, position_ticket=pos.ticket,
                   account_login=ctx.acct.login, instrument_id=ctx.inst.id, side=closing_side,
                   entry=DealEntry.OUT, reason=reason, volume=volume, price=price, price_requested=requested,
                   slippage_points=slip, quote_bid=q.bid, quote_ask=q.ask, quote_sequence=q.sequence,
                   quote_source_ts=_ts(q.source_ts_ms), profit=profit, commission=fee, swap=swap_part,
                   conversion_rate=conv, journal_entry_id=booked.entry_id if booked else None, executed_at=now))

        closed_before = pos.volume_initial - before
        old = {"volume": before, "margin": pos.margin}
        pos.price_close = price if pos.price_close is None else q_price(
            (pos.price_close * closed_before + price * volume) / (closed_before + volume), ctx.inst.digits)
        pos.realized_profit += profit
        pos.swap -= swap_part
        pos.commission += fee
        pos.margin = q_money(pos.margin * remaining / before)
        pos.volume = remaining
        if remaining == 0:
            pos.status, pos.closed_at, pos.close_reason, pos.margin = PositionStatus.CLOSED, now, reason, ZERO
        order.state, order.volume_current, order.price_fill, order.done_at = OrderState.FILLED, ZERO, price, now
        self._event(s, pos, PositionEventType.CLOSED if remaining == 0 else PositionEventType.PARTIAL_CLOSE,
                    reason, deal_ticket, old=old, new={"volume": remaining, "margin": pos.margin, "profit": profit})
        await s.flush()
        if remaining == 0 and not await open_positions(s, ctx.acct.login) and not await s.scalar(
                select(func.count()).select_from(Order).where(Order.account_login == ctx.acct.login,
                                                              Order.state == OrderState.PLACED)):
            await wallets.sweep_to_wallet(s, ctx.acct, key=f"auto-sweep:{deal_ticket}")
        return await self._result_of(s, ctx.acct, order, profit=profit)

    # ================================================================ market + pending submit
    async def submit(self, s: AsyncSession, *, login: int, req: OrderRequest,
                     reason: TradeReason = TradeReason.CLIENT) -> ExecResult:
        if req.volume <= 0:
            raise ApiError(422, "INVALID_VOLUME", "volume must be positive")
        pending = req.order_type in PENDING
        if pending and req.price is None:
            raise ApiError(422, "INVALID_PRICE", "pending orders need a trigger price")
        expiration = self._expiration(req) if pending else None
        if pending:
            req = replace(req, expiration_at=expiration)
        ctx = await self._ctx(s, login, symbol=req.symbol)
        replay = await self._replay(s, ctx, req.client_request_id, lambda o: (
            o.action == OrderAction.OPEN and o.order_type == req.order_type and o.volume_initial == req.volume
            and o.instrument_id == ctx.inst.id))
        if replay is not None:
            return replay

        order = self._new_order(ctx, order_type=req.order_type, action=OrderAction.OPEN, volume=req.volume,
                                reason=reason, req=req, price_requested=None if pending else req.price)
        s.add(order)
        await s.flush()

        if (denied := self._client_may_trade(ctx)) is not None:
            raise self._fail(order, *denied, status=403)
        if ctx.inst.trade_mode not in (SymbolTradeMode.FULL, SymbolTradeMode.LONG_ONLY):
            raise self._fail(order, "TRADE_MODE", f"{ctx.inst.symbol} is {ctx.inst.trade_mode.value.lower()}")
        if ctx.inst.trade_mode == SymbolTradeMode.LONG_ONLY and side_of(req.order_type) != Side.BUY:
            raise self._fail(order, "BUY_ONLY", f"{ctx.inst.symbol} can only be bought (to open a position)", status=403)
        if not await self._market_open(s, ctx):
            raise self._fail(order, "MARKET_CLOSED", f"{ctx.inst.symbol} is outside its trading session")
        if (bad := validate_volume(req.volume, ctx.spec)) is not None:
            raise self._fail(order, bad, f"volume {req.volume} not allowed", status=422)
        for name, v in (("price", req.price), ("sl", req.sl), ("tp", req.tp)):
            if v is not None and (v <= 0 or not on_grid(v, ctx.inst.digits)):
                raise self._fail(order, f"INVALID_{name.upper()}", f"{name} must be a positive price with "
                                 f"at most {ctx.inst.digits} decimals", status=422)
        try:
            q = self._quote(ctx)
        except ApiError as exc:
            raise self._fail(order, exc.code, exc.message) from None
        side = side_of(req.order_type)

        if pending:
            if (bad := check_pending_price(req.order_type, req.price, q.bid, q.ask, ctx.stops)) is not None:  # type: ignore[arg-type]
                raise self._fail(order, bad, f"{req.order_type.value} price {req.price} is on the wrong side of "
                                 f"the market (bid {q.bid} / ask {q.ask})")
            if (bad := check_stops(side, req.sl, req.tp, req.price, ctx.stops)) is not None:  # type: ignore[arg-type]
                raise self._fail(order, bad, "SL/TP too close to, or on the wrong side of, the order price")
            order.state = OrderState.PLACED
            await s.flush()
            return await self._result_of(s, ctx.acct, order)

        fill = open_price(side, q.bid, q.ask)
        if req.price is not None:  # the client quoted a price: enforce the max deviation
            dev = req.deviation_points if req.deviation_points is not None else ctx.inst.max_deviation_points
            if slippage_points(side, req.price, fill, ctx.inst.digits) > dev:
                raise self._fail(order, "REQUOTE", f"price moved to {fill} (more than {dev} points)")
        if (bad := check_stops(side, req.sl, req.tp, close_price(side, q.bid, q.ask), ctx.stops)) is not None:
            raise self._fail(order, bad, "SL/TP too close to, or on the wrong side of, the market")
        return await self._fill_open(s, ctx, order, side, req.volume, q, reason, req.sl, req.tp, req.price)

    def _expiration(self, req: OrderRequest) -> datetime | None:
        now = self.clock()
        if req.time_in_force == OrderTimeInForce.DAY:
            return datetime.combine(now.date() + timedelta(days=1), time.min, tzinfo=UTC)
        if req.time_in_force == OrderTimeInForce.SPECIFIED:
            if req.expiration_at is None or req.expiration_at <= now:
                raise ApiError(422, "INVALID_EXPIRATION", "expiration must be in the future")
            return req.expiration_at
        return None

    # ================================================================ close / modify
    async def _locked_position(self, s: AsyncSession, login: int, ticket: int) -> Position:
        pos = await s.scalar(select(Position).where(Position.ticket == ticket).with_for_update())
        if pos is None or pos.account_login != login:
            raise ApiError(404, "POSITION_NOT_FOUND", "no such position")
        return pos

    async def close(self, s: AsyncSession, *, login: int, ticket: int, volume: Decimal | None = None,
                    price: Decimal | None = None, deviation_points: int | None = None,
                    client_request_id: str | None = None, reason: TradeReason = TradeReason.CLIENT,
                    trigger_quote: PricedQuote | None = None) -> ExecResult:
        acct = await ledger.lock_account(s, login)  # account first, then the position
        pos = await self._locked_position(s, login, ticket)
        ctx = await self._ctx(s, acct.login, instrument_id=pos.instrument_id)
        vol = pos.volume if volume is None else volume
        # A retried FULL close arrives with volume=None after the position is already at 0 lots:
        # match it on the position alone, or a network retry would look like a different order.
        replay = await self._replay(s, ctx, client_request_id, lambda o: (
            o.action == OrderAction.CLOSE and o.position_ticket == ticket
            and (volume is None or o.volume_initial == volume)))
        if replay is not None:
            return replay
        if pos.status != PositionStatus.OPEN:
            raise ApiError(409, "POSITION_CLOSED", "position is already closed")
        if vol <= 0:
            raise ApiError(422, "INVALID_VOLUME", "volume must be positive")
        closing = OrderType.SELL if pos.side == Side.BUY else OrderType.BUY
        order = self._new_order(ctx, order_type=closing, action=OrderAction.CLOSE, volume=vol, reason=reason,
                                position_ticket=ticket, price_requested=price,
                                req=OrderRequest(ctx.inst.symbol, closing, vol, deviation_points=deviation_points,
                                                 client_request_id=client_request_id))
        s.add(order)
        await s.flush()
        if reason not in SYSTEM_REASONS and (denied := self._client_may_trade(ctx)) is not None:
            raise self._fail(order, *denied, status=403)
        hold = ctx.group.min_close_seconds or 0
        if reason not in SYSTEM_REASONS and hold > 0:
            ready = pos.opened_at + timedelta(seconds=hold)
            wait = int((ready - self.clock()).total_seconds()) + 1
            if wait > 0:
                raise self._fail(order, "TOO_SOON",
                                 f"You can't exit before {hold} seconds after the trade opens. "
                                 f"Try again in {wait} seconds.", status=403)
        remaining = pos.volume - vol
        if vol > pos.volume or (remaining > 0 and (validate_volume(vol, ctx.spec) is not None
                                                   or remaining < ctx.spec.volume_min)):
            raise self._fail(order, "INVALID_VOLUME", f"can't close {vol} of {pos.volume} qty", status=422)
        try:
            q = self._quote(ctx, closing=True)
        except ApiError as exc:
            raise self._fail(order, exc.code, exc.message) from None
        if price is not None and reason == TradeReason.CLIENT:
            dev = deviation_points if deviation_points is not None else ctx.inst.max_deviation_points
            fill = close_price(pos.side, q.bid, q.ask)
            closing_side = Side.SELL if pos.side == Side.BUY else Side.BUY
            if slippage_points(closing_side, price, fill, ctx.inst.digits) > dev:
                raise self._fail(order, "REQUOTE", f"price moved to {fill} (more than {dev} points)")
        if trigger_quote is not None and reason in (TradeReason.SL, TradeReason.TP):
            q = trigger_quote  # the deal keeps the quote that reached the level
        return await self._fill_close(s, ctx, order, pos, vol, q, reason, price)

    async def modify_position(self, s: AsyncSession, *, login: int, ticket: int, sl: Decimal | None,
                              tp: Decimal | None) -> Position:
        acct = await ledger.lock_account(s, login)
        pos = await self._locked_position(s, login, ticket)
        ctx = await self._ctx(s, acct.login, instrument_id=pos.instrument_id)
        if pos.status != PositionStatus.OPEN:
            raise ApiError(409, "POSITION_CLOSED", "position is already closed")
        if (denied := self._client_may_trade(ctx)) is not None:
            raise ApiError(403, *denied)
        for name, v in (("sl", sl), ("tp", tp)):
            if v is not None and (v <= 0 or not on_grid(v, ctx.inst.digits)):
                raise ApiError(422, f"INVALID_{name.upper()}", f"{name} must be a positive on-grid price")
        q = self._quote(ctx, closing=True)
        ref = close_price(pos.side, q.bid, q.ask)
        if within_freeze(pos.sl, ref, ctx.freeze) or within_freeze(pos.tp, ref, ctx.freeze):
            raise ApiError(409, "FROZEN", "SL/TP is too close to the market to modify")
        if (bad := check_stops(pos.side, sl, tp, ref, ctx.stops)) is not None:
            raise ApiError(409, bad, "SL/TP too close to, or on the wrong side of, the market")
        old = {"sl": pos.sl, "tp": pos.tp}
        pos.sl, pos.tp = sl, tp
        self._event(s, pos, PositionEventType.SLTP_MODIFIED, TradeReason.CLIENT, old=old, new={"sl": sl, "tp": tp})
        await s.flush()
        return pos

    # ================================================================ pending: cancel / modify
    async def _locked_order(self, s: AsyncSession, login: int, ticket: int) -> Order:
        o = await s.scalar(select(Order).where(Order.ticket == ticket).with_for_update())
        if o is None or o.account_login != login:
            raise ApiError(404, "ORDER_NOT_FOUND", "no such order")
        if o.state != OrderState.PLACED:
            raise ApiError(409, "ORDER_NOT_ACTIVE", f"order is {o.state.value.lower()}")
        return o

    async def cancel_order(self, s: AsyncSession, *, login: int, ticket: int,
                           reason: TradeReason = TradeReason.CLIENT) -> Order:
        await ledger.lock_account(s, login)
        o = await self._locked_order(s, login, ticket)
        o.state, o.done_at = (OrderState.EXPIRED if reason == TradeReason.EXPIRATION else OrderState.CANCELED,
                              self.clock())
        await s.flush()
        return o

    async def modify_order(self, s: AsyncSession, *, login: int, ticket: int, price: Decimal,
                           sl: Decimal | None, tp: Decimal | None) -> Order:
        acct = await ledger.lock_account(s, login)
        o = await self._locked_order(s, login, ticket)
        ctx = await self._ctx(s, acct.login, instrument_id=o.instrument_id)
        if (denied := self._client_may_trade(ctx)) is not None:
            raise ApiError(403, *denied)
        for name, v in (("price", price), ("sl", sl), ("tp", tp)):
            if v is not None and (v <= 0 or not on_grid(v, ctx.inst.digits)):
                raise ApiError(422, f"INVALID_{name.upper()}", f"{name} must be a positive on-grid price")
        q = self._quote(ctx)
        market = q.ask if side_of(o.order_type) == Side.BUY else q.bid
        if within_freeze(o.price_trigger, market, ctx.freeze):
            raise ApiError(409, "FROZEN", "order is too close to the market to modify")
        if (bad := check_pending_price(o.order_type, price, q.bid, q.ask, ctx.stops)) is not None:
            raise ApiError(409, bad, "price is on the wrong side of the market")
        if (bad := check_stops(side_of(o.order_type), sl, tp, price, ctx.stops)) is not None:
            raise ApiError(409, bad, "SL/TP too close to, or on the wrong side of, the order price")
        o.price_trigger, o.sl, o.tp = price, sl, tp
        await s.flush()
        return o

    # ================================================================ estimate (order window)
    async def estimate(self, s: AsyncSession, *, login: int, symbol: str, order_type: OrderType,
                       volume: Decimal, price: Decimal | None = None) -> Estimate:
        """What this order would need right now: margin, commission, free margin. Read-only:
        takes no lock and records nothing (the real order re-checks everything)."""
        ctx = await self._ctx(s, login, symbol=symbol, lock=False)
        side = side_of(order_type)
        live = True
        try:
            q = self._quote(ctx)
            ref_bid, ref_ask = q.bid, q.ask
        except ApiError:
            last = self.prices.display(ctx.gid, symbol) if ctx.gid is not None else None
            if last is None:
                return Estimate(symbol, None, False, MarginCheck(error=("PRICE_STALE", "no price")))
            live, ref_bid, ref_ask = False, last.bid, last.ask
        fill = price if order_type in PENDING and price is not None else open_price(side, ref_bid, ref_ask)
        checked = await self._check_margin(s, ctx, side, volume, fill)
        if checked.margin is not None and checked.free_margin is not None:
            # the tradable fund includes the wallet (deposit + credit): trades draw from it by themselves
            usd = await wallets.available_usd(s, ctx.acct.user_id)
            extra = q_money(usd if ctx.acct.currency.value == "USD" else usd * 100)
            free = checked.free_margin + extra
            error = checked.error
            if error is not None and error[0] == "NOT_ENOUGH_MONEY" and free - checked.margin - (checked.commission or ZERO) >= 0:
                error = None
            checked = replace(checked, free_margin=free, error=error)
        return Estimate(symbol, fill, live, checked)

    # ================================================================ worker entry points
    async def trigger_pending(self, s: AsyncSession, *, order_ticket: int,
                              seen: Sequence[tuple[datetime, PricedQuote]] = ()) -> ExecResult | None:
        """Fill, at its set price, a pending order whose price is reached now or was reached by one
        of the `seen` quotes since the order was last changed. Re-checked under lock.
        Returns None if there's nothing to do (already handled, not reached, no live price)."""
        login = await s.scalar(select(Order.account_login).where(Order.ticket == order_ticket))
        if login is None:
            return None
        await ledger.lock_account(s, login)
        o = await s.scalar(select(Order).where(Order.ticket == order_ticket).with_for_update())
        if o is None or o.state != OrderState.PLACED:
            return None
        ctx = await self._ctx(s, login, instrument_id=o.instrument_id)
        try:
            q = self._quote(ctx)
        except ApiError:
            return None  # no live price: try again on a later tick
        since = o.updated_at + SEEN_MARGIN  # a quote from before this price was set must never count
        for at, old in seen:
            if (at > since and (o.expiration_at is None or at <= o.expiration_at)
                    and pending_triggered(o.order_type, o.price_trigger, old.bid, old.ask)):  # type: ignore[arg-type]
                q = old  # the quote that reached it: checked against and kept on the deal
                break
        else:
            if not pending_triggered(o.order_type, o.price_trigger, q.bid, q.ask):  # type: ignore[arg-type]
                return None
        if not await self._market_open(s, ctx):
            return None  # outside the trading session: the order waits for the next session
        o.triggered_at = self.clock()
        if (denied := self._client_may_trade(ctx)) is not None:
            raise self._fail(o, *denied)
        side = side_of(o.order_type)
        if check_stops(side, o.sl, o.tp, close_price(side, q.bid, q.ask), ctx.stops) is not None:
            # the market gapped through the order's own SL/TP: filling would close it at once
            raise self._fail(o, "INVALID_STOPS", "market gapped past the order's SL/TP")
        return await self._fill_open(s, ctx, o, side, o.volume_initial, q, o.reason, o.sl, o.tp, o.price_trigger,
                                     at_price=o.price_trigger)

    async def trigger_stop(self, s: AsyncSession, *, position_ticket: int,
                           seen: Sequence[tuple[datetime, PricedQuote]] = ()) -> ExecResult | None:
        """Close a position whose SL or TP is hit now, or was reached by one of the `seen` quotes
        (arrival time, group price) received after its levels were last set, even if the price has
        since moved back. Re-checked under lock; needs a live price to book the close."""
        login = await s.scalar(select(Position.account_login).where(Position.ticket == position_ticket))
        if login is None:
            return None
        await ledger.lock_account(s, login)
        pos = await s.scalar(select(Position).where(Position.ticket == position_ticket).with_for_update())
        if pos is None or pos.status != PositionStatus.OPEN:
            return None  # closed meanwhile (client, other trigger, stop-out)
        ctx = await self._ctx(s, login, instrument_id=pos.instrument_id)
        try:
            q = self._quote(ctx, closing=True)
        except ApiError:
            return None
        why, touched = None, None
        if seen:
            since = await s.scalar(select(func.max(PositionEvent.created_at)).where(
                PositionEvent.position_ticket == position_ticket,
                PositionEvent.event_type.in_((PositionEventType.OPENED, PositionEventType.SLTP_MODIFIED))))
            if since is not None:
                since += SEEN_MARGIN  # a quote from before the level existed must never count
                for at, old in seen:  # oldest first: whichever level was reached first wins
                    if at > since and (why := stop_hit(pos.side, pos.sl, pos.tp, old.bid, old.ask)) is not None:
                        touched = old
                        break
        if why is None:
            why = stop_hit(pos.side, pos.sl, pos.tp, q.bid, q.ask)
        if why is None:
            return None
        level = pos.sl if why == TradeReason.SL else pos.tp
        return await self.close(s, login=login, ticket=position_ticket, price=level, reason=why,
                                trigger_quote=touched)

    async def due_for_expiry(self, s: AsyncSession) -> list[int]:
        now = self.clock()
        return list((await s.scalars(select(Order.ticket).where(
            Order.state == OrderState.PLACED, Order.expiration_at.is_not(None), Order.expiration_at <= now)
            .order_by(Order.ticket))).all())

    async def expire_order(self, s: AsyncSession, *, order_ticket: int) -> bool:
        """Expire one PLACED order past its expiration (under its account lock)."""
        login = await s.scalar(select(Order.account_login).where(Order.ticket == order_ticket))
        if login is None:
            return False
        await ledger.lock_account(s, login)
        o = await s.scalar(select(Order).where(Order.ticket == order_ticket).with_for_update())
        now = self.clock()
        if o is None or o.state != OrderState.PLACED or o.expiration_at is None or o.expiration_at > now:
            return False
        o.state, o.done_at = OrderState.EXPIRED, now
        await s.flush()
        return True
