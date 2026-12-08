"""Risk engine (docs/risk-engine.md): margin call, stop-out, NBP, margin recalculation, swaps.

All money-affecting work takes the trading-account lock first (the same lock the
engine and clients use), so a stop-out can't race a client close or an SL.

Valuation for risk: an open position is valued at its LIVE price when there is one,
else at its last known price (so a quiet symbol doesn't hide losses elsewhere). Only
positions with a LIVE price are ever closed (engine.close enforces it), and an account
whose positions can't be valued at all is never liquidated.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.errors import ApiError
from app.engine.service import TradingEngine
from app.finance.calc import (
    AccountState,
    LeverageTierRule,
    account_state,
    close_price,
    effective_leverage,
    margin_required,
    notional_usd,
)
from app.finance.fx import convert
from app.finance.money import ZERO, q_money
from app.models import (
    AccountGroup,
    GroupSymbol,
    Instrument,
    LeverageTier,
    Position,
    PositionEvent,
    RiskEvent,
    SwapCharge,
    TradingAccount,
)
from app.models.enums import PositionEventType, PositionStatus, RiskEventType, SwapMode, TradeReason
from app.risk.policy import (
    last_rollover_day,
    liquidation_candidate,
    rollover_instant,
    rollover_multiplier,
    swap_amount,
)
from app.services import ledger
from app.services import wallet as wallets
from app.services.account_state import open_positions, spec_of

log = logging.getLogger(__name__)

_LOG_EVERY_S = 60.0  # a permanently failing account would otherwise log twice a second


def _utc_now() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True, slots=True)
class AccountRisk:
    login: int
    group: str
    state: AccountState
    margin_call_level: Decimal
    stop_out_level: Decimal
    margin_call_active: bool
    closable: frozenset[int]  # positions with a live price
    margins: dict[int, Decimal]

    @property
    def in_margin_call(self) -> bool:
        ml = self.state.margin_level
        return ml is not None and ml < self.margin_call_level

    @property
    def stop_out_due(self) -> bool:
        # credit counts as equity, so a client with credit only can trade; the normal stop-out level applies
        ml = self.state.margin_level
        return ml is not None and ml < self.stop_out_level


class RiskService:
    def __init__(self, sm: async_sessionmaker, engine: TradingEngine, *, swap_rollover_hour_utc: int = 22,
                 clock: Callable[[], datetime] = _utc_now) -> None:
        self.sm = sm
        self.engine = engine
        self.prices = engine.prices
        self.swap_hour = swap_rollover_hour_utc
        self.clock = clock
        self.failures = 0  # accounts or positions skipped because processing them raised
        self._logged: dict[tuple[str, int], float] = {}

    def _failed(self, what: str, login: int) -> None:
        """Call from an `except` block. One bad account must not leave the others unprotected:
        record it, and let the caller carry on with the next one."""
        self.failures += 1
        now = time.monotonic()
        if now - self._logged.get((what, login), -_LOG_EVERY_S) >= _LOG_EVERY_S:
            self._logged[(what, login)] = now
            log.exception("%s failed for account %s; other accounts continue", what, login)

    # ================================================================ evaluation
    async def evaluate(self, s: AsyncSession, acct: TradingAccount, group: AccountGroup) -> AccountRisk:
        gid = self.prices.pricing().group_id(group.name)
        positions = await open_positions(s, acct.login)
        live: dict[str, tuple[Decimal, Decimal]] = {}

        def quote(symbol: str) -> tuple[Decimal, Decimal] | None:
            if gid is None:
                return None
            r = self.prices.executable(gid, symbol, closing=True)
            if r.ok:
                live[symbol] = (r.quote.bid, r.quote.ask)
                return live[symbol]
            last = self.prices.display(gid, symbol)
            return None if last is None else (last.bid, last.ask)

        st = account_state(currency=acct.currency.value, balance=acct.balance, credit=acct.credit,
                           positions=((p, spec, quote(p.symbol)) for p, spec in positions),
                           rates=self.engine.display_rates)
        return AccountRisk(login=acct.login, group=group.name, state=st, margin_call_level=group.margin_call_level,
                           stop_out_level=group.stop_out_level, margin_call_active=acct.margin_call_active,
                           closable=frozenset(p.ticket for p, _ in positions if p.symbol in live),
                           margins={p.ticket: p.margin for p, _ in positions})

    async def logins_with_positions(self, s: AsyncSession) -> list[int]:
        return list((await s.scalars(select(Position.account_login).distinct()
                                     .where(Position.status == PositionStatus.OPEN))).all())

    async def scan(self) -> list[AccountRisk]:
        """Unlocked snapshot of every account with open positions (for monitoring and to decide
        which accounts need locked action). Decisions are re-made under lock."""
        async with self.sm() as s:
            out = []
            for login in await self.logins_with_positions(s):
                try:
                    acct = await s.get(TradingAccount, login)
                    group = await s.get(AccountGroup, acct.group_id)
                    out.append(await self.evaluate(s, acct, group))
                except Exception:
                    self._failed("risk evaluation", login)
                    await s.rollback()  # a database error would otherwise poison the rest of the scan
        return out

    def _event(self, s: AsyncSession, risk: AccountRisk, kind: RiskEventType, position_ticket: int | None = None,
               details: dict | None = None) -> None:
        st = risk.state
        s.add(RiskEvent(account_login=risk.login, event_type=kind, position_ticket=position_ticket,
                        balance=st.balance, credit=st.credit, equity=q_money(st.equity), margin=st.margin,
                        margin_level=st.margin_level, details=details))

    # ================================================================ margin call / stop-out
    async def check_account(self, login: int) -> AccountRisk:
        """Update the margin-call flag (with an event per transition) under lock."""
        async with self.sm() as s, s.begin():
            acct = await ledger.lock_account(s, login)
            group = await s.get(AccountGroup, acct.group_id)
            risk = await self.evaluate(s, acct, group)
            if risk.in_margin_call != acct.margin_call_active:
                acct.margin_call_active = risk.in_margin_call
                self._event(s, risk, RiskEventType.MARGIN_CALL if risk.in_margin_call
                            else RiskEventType.MARGIN_CALL_CLEARED,
                            details={"margin_call_level": str(group.margin_call_level)})
                log.warning("account %s %s (margin level %s)", login,
                            "MARGIN CALL" if risk.in_margin_call else "margin call cleared", risk.state.margin_level)
            return risk

    async def top_up(self, login: int) -> bool:
        """The client's tradable fund is the wallet (deposit + credit) plus the account: when the account's
        margin level falls under the margin-call level, bring in from the wallet what lifts it a little
        above that level. Margin call and stop-out only follow once the wallet has nothing left."""
        async with self.sm() as s, s.begin():
            acct = await ledger.lock_account(s, login)
            group = await s.get(AccountGroup, acct.group_id)
            risk = await self.evaluate(s, acct, group)
            st = risk.state
            if not st.complete or st.margin <= 0 or st.margin_level is None or st.margin_level >= group.margin_call_level:
                return False
            target = st.margin * group.margin_call_level * Decimal("1.05") / 100
            short = q_money(target - st.equity)
            moved = await wallets.auto_fund(s, acct, short, key=f"auto-topup:{login}:{time.time_ns()}")
            if moved:
                log.warning("account %s topped up from the wallet (margin level was %s)", login, st.margin_level)
            return moved

    async def stop_out(self, login: int, *, max_steps: int = 500) -> int:
        """Close positions (worst first) until the margin level is back at/above the stop-out
        level. One position per transaction, each re-evaluated under lock. Returns closes done."""
        closed = 0
        for step in range(max_steps):
            async with self.sm() as s:
                try:
                    acct = await ledger.lock_account(s, login)
                    group = await s.get(AccountGroup, acct.group_id)
                    risk = await self.evaluate(s, acct, group)
                    if not risk.stop_out_due:
                        await s.rollback()
                        break
                    if not risk.state.complete:
                        # equity can't be computed: never liquidate on a guess
                        log.error("stop-out of %s deferred: unpriced %s", login, risk.state.unpriced)
                        await s.rollback()
                        break
                    ticket = liquidation_candidate(risk.state.positions, risk.margins, set(risk.closable))
                    if ticket is None:
                        log.error("stop-out of %s deferred: no position has a live price", login)
                        await s.rollback()
                        break
                    if step == 0:
                        self._event(s, risk, RiskEventType.STOP_OUT,
                                    details={"stop_out_level": str(group.stop_out_level)})
                    result = await self.engine.close(s, login=login, ticket=ticket, reason=TradeReason.STOP_OUT)
                    self._event(s, risk, RiskEventType.LIQUIDATION, position_ticket=ticket,
                                details={"profit": str(result.profit), "deal": result.deal_ticket,
                                         "margin_level_before": str(risk.state.margin_level)})
                    await s.commit()
                    closed += 1
                    log.warning("STOP-OUT %s: closed #%s (profit %s, level was %s%%)", login, ticket,
                                result.profit, risk.state.margin_level)
                except ApiError as exc:
                    await (s.commit() if exc.commit else s.rollback())
                    log.error("stop-out close on %s failed: %s", login, exc.code)
                    break
        if closed:
            await self.settle_negative_balance(login)
            await self.check_account(login)
        return closed

    async def settle_negative_balance(self, login: int) -> None:
        """Nothing open and balance < 0 (after a stop-out, or a client closing a loser while
        credit kept the account above stop-out): forfeit credit if the group says so, then NBP
        absorbs the loss. Without this the client could keep trading on credit while owing money."""
        async with self.sm() as s, s.begin():
            acct = await ledger.lock_account(s, login)
            group = await s.get(AccountGroup, acct.group_id)
            open_n = await s.scalar(select(func.count()).select_from(Position).where(
                Position.account_login == login, Position.status == PositionStatus.OPEN))
            if open_n or acct.balance >= 0:
                return
            if group.forfeit_credit_on_stop_out and acct.credit > 0:
                await ledger.credit_out(s, login=login, amount=acct.credit,
                                        idempotency_key=f"stopout-credit:{login}:{acct.version}",
                                        description="Credit forfeited after stop-out")
            before = acct.balance
            result = await ledger.reset_negative_balance(s, login=login)
            if result is not None:
                risk = await self.evaluate(s, acct, group)
                self._event(s, risk, RiskEventType.NEGATIVE_BALANCE_RESET,
                            details={"absorbed": str(-before), "entry": result.entry_id})

    async def negative_without_positions(self, s: AsyncSession) -> list[int]:
        has_open = select(Position.ticket).where(Position.account_login == TradingAccount.login,
                                                 Position.status == PositionStatus.OPEN).exists()
        return list((await s.scalars(select(TradingAccount.login).where(TradingAccount.balance < 0, ~has_open))).all())

    async def run_once(self) -> dict[str, int]:
        """One monitoring pass: margin-call transitions, stop-outs, negative-balance settlement.
        `failed` counts the steps skipped because one account raised."""
        before = self.failures
        stats = {"accounts": 0, "margin_calls": 0, "stop_outs": 0, "closed": 0, "nbp": 0}
        async with self.sm() as s:
            negatives = await self.negative_without_positions(s)
        for login in negatives:
            try:
                await self.settle_negative_balance(login)
                stats["nbp"] += 1
            except Exception:
                self._failed("negative balance settlement", login)
        for risk in await self.scan():
            stats["accounts"] += 1
            if risk.in_margin_call:
                try:
                    if await self.top_up(risk.login):
                        risk = await self.check_account(risk.login)  # fresh numbers after the top-up
                except Exception:
                    self._failed("wallet top-up", risk.login)
            if not (risk.in_margin_call != risk.margin_call_active or risk.stop_out_due):
                continue
            due = risk.stop_out_due
            try:
                locked = await self.check_account(risk.login)
                stats["margin_calls"] += int(locked.in_margin_call)
                due = locked.stop_out_due
            except Exception:  # failing to record a margin call must not cancel the stop-out
                self._failed("margin-call check", risk.login)
            if due:
                stats["stop_outs"] += 1
                try:
                    stats["closed"] += await self.stop_out(risk.login)  # re-checks under lock
                except Exception:
                    self._failed("stop-out", risk.login)
        stats["failed"] = self.failures - before
        return stats

    # ================================================================ margin recalculation
    async def recalc_margins(self) -> int:
        """Re-price each open position's held margin at current prices/rates (EUR margin moves
        with EURUSD, CFD margin with the price). Positions without a live price keep theirs."""
        updated = 0
        async with self.sm() as s:
            logins = await self.logins_with_positions(s)
        for login in logins:
            try:
                async with self.sm() as s, s.begin():
                    acct = await ledger.lock_account(s, login)
                    group = await s.get(AccountGroup, acct.group_id)
                    gid = self.prices.pricing().group_id(group.name)
                    tiers = [LeverageTierRule(t.instrument_id, t.notional_from_usd, t.max_leverage) for t in
                             (await s.scalars(select(LeverageTier).where(LeverageTier.group_id == group.id))).all()]
                    rows = (await s.execute(select(Position, Instrument).join(Instrument, Instrument.id ==
                                                                              Position.instrument_id)
                                            .where(Position.account_login == login,
                                                   Position.status == PositionStatus.OPEN)
                                            .with_for_update(of=Position))).all()
                    lots: dict[int, Decimal] = {}
                    for p, _ in rows:
                        lots[p.instrument_id] = lots.get(p.instrument_id, ZERO) + p.volume
                    for p, inst in rows:
                        r = self.prices.executable(gid, inst.symbol, closing=True) if gid is not None else None
                        if r is None or not r.ok:
                            continue
                        spec = spec_of(inst, group.lot_multiplier)
                        px = close_price(p.side, r.quote.bid, r.quote.ask)
                        notional = notional_usd(spec, lots[p.instrument_id], px, self.engine.rates)
                        if notional is None:
                            continue
                        lev = effective_leverage(acct.leverage, tiers, inst.id, notional)
                        m = margin_required(spec, p.volume, px, lev, acct.currency.value, self.engine.rates)
                        if m is not None and m != p.margin:
                            p.margin = m
                            updated += 1
            except Exception:
                self._failed("margin re-pricing", login)
        return updated

    # ================================================================ swaps
    async def rollover(self, day: date) -> int:
        """Accrue one rollover's swap on every position open at that rollover instant.
        Idempotent per (position, day) via swap_charges' primary key."""
        instant = rollover_instant(day, self.swap_hour)
        query = select(Position.ticket, Position.account_login).where(
            Position.status == PositionStatus.OPEN, Position.opened_at < instant,
            ~select(SwapCharge.position_ticket).where(SwapCharge.position_ticket == Position.ticket,
                                                      SwapCharge.rollover_date == day).exists())
        if day.isoweekday() >= 6:  # only symbols charged every night: don't lock other accounts for nothing
            query = query.where(Position.instrument_id.in_(
                select(Instrument.id).where(Instrument.triple_swap_day == 0)))
        async with self.sm() as s:
            due = (await s.execute(query.order_by(Position.account_login, Position.ticket))).all()
        charged = 0
        for ticket, login in due:
            try:
                async with self.sm() as s, s.begin():
                    acct = await ledger.lock_account(s, login)
                    pos = await s.scalar(select(Position).where(Position.ticket == ticket).with_for_update())
                    if pos is None or pos.status != PositionStatus.OPEN:
                        continue
                    if await s.get(SwapCharge, (ticket, day)) is not None:
                        continue
                    inst = await s.get(Instrument, pos.instrument_id)
                    days = rollover_multiplier(day, inst.triple_swap_day)
                    if days == 0:
                        continue
                    gsym = await s.get(GroupSymbol, (acct.group_id, inst.id))
                    long_ = gsym.swap_long if gsym is not None and gsym.swap_long is not None else inst.swap_long
                    short = gsym.swap_short if gsym is not None and gsym.swap_short is not None else inst.swap_short
                    multiplier = (await s.get(AccountGroup, acct.group_id)).lot_multiplier
                    raw = swap_amount(mode=inst.swap_mode, side=pos.side, lots=pos.volume, swap_long=long_,
                                      swap_short=short, point=Decimal(1).scaleb(-inst.digits),
                                      contract_size=inst.contract_size * multiplier) * days
                    if inst.swap_mode == SwapMode.POINTS and raw != 0:
                        raw = convert(self.engine.display_rates, raw, inst.profit_currency, acct.currency.value)
                        if raw is None:
                            log.error("swap for #%s skipped: no %s->%s rate", ticket, inst.profit_currency,
                                      acct.currency.value)
                            continue
                    amount = q_money(raw)
                    s.add(SwapCharge(position_ticket=ticket, rollover_date=day, days=days, amount=amount))
                    pos.swap += amount  # accrued; realized into the balance on the OUT deal
                    s.add(PositionEvent(position_ticket=ticket, event_type=PositionEventType.SWAP_CHARGED,
                                        reason=TradeReason.CLIENT, new_values={"date": day.isoformat(),
                                                                               "days": days, "amount": str(amount)}))
                    charged += 1
            except Exception:
                self._failed("swap charge", login)
        return charged

    async def run_due_rollovers(self, lookback_days: int = 3) -> int:
        """Process the latest rollovers (catching up after downtime); each is idempotent."""
        last = last_rollover_day(self.clock(), self.swap_hour)
        n = 0
        for back in range(lookback_days - 1, -1, -1):
            n += await self.rollover(last - timedelta(days=back))
        return n
