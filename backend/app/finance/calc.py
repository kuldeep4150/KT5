"""Margin, P&L and account-state arithmetic (pure, Decimal-only).

Conventions (MT5):
* BUY opens at ask and is valued/closed at bid; SELL opens at bid, closes at ask.
* Profit (profit currency) = (close - open) * lots * contract_size, sign-flipped for SELL.
* Margin (margin currency):
    FOREX: lots * contract_size / leverage * margin_rate
    CFD:   lots * contract_size * price / leverage * margin_rate
  then converted to the account currency.
* Equity = Balance + Credit + sum(floating P&L + accrued swap) over open positions.
  Commission is already in Balance (posted when charged) and is NOT added again.
* Free margin = Equity - Margin. Margin level % = Equity / Margin * 100, None if no margin.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from decimal import Decimal

from app.finance.fx import RateSource, convert
from app.finance.money import HUNDRED, ZERO, q_money
from app.models.enums import MarginCalcMode, Side


@dataclass(frozen=True, slots=True)
class InstrumentSpec:
    instrument_id: int
    symbol: str
    digits: int
    contract_size: Decimal
    margin_calc_mode: MarginCalcMode
    margin_rate: Decimal
    margin_currency: str
    profit_currency: str
    volume_min: Decimal = Decimal("0.01")
    volume_max: Decimal = Decimal("100")
    volume_step: Decimal = Decimal("0.01")


@dataclass(frozen=True, slots=True)
class PositionView:
    ticket: int
    symbol: str
    side: Side
    volume: Decimal
    price_open: Decimal
    margin: Decimal  # account currency, as held
    swap: Decimal = ZERO  # accrued, account currency


@dataclass(frozen=True, slots=True)
class PositionValue:
    ticket: int
    price_current: Decimal | None
    profit: Decimal | None  # account currency, 2 dp; None if it can't be priced


@dataclass(frozen=True, slots=True)
class AccountState:
    currency: str
    balance: Decimal
    credit: Decimal
    floating: Decimal  # sum of priced positions' profit
    swap: Decimal
    equity: Decimal
    margin: Decimal
    free_margin: Decimal
    margin_level: Decimal | None  # %, None when margin == 0
    positions: tuple[PositionValue, ...]
    unpriced: tuple[str, ...]  # symbols with no usable price: equity is NOT reliable

    @property
    def complete(self) -> bool:
        """True only if every open position was valued. Risk and money decisions require it."""
        return not self.unpriced


# ------------------------------------------------------------------ prices / volume
def open_price(side: Side, bid: Decimal, ask: Decimal) -> Decimal:
    return ask if side == Side.BUY else bid


def close_price(side: Side, bid: Decimal, ask: Decimal) -> Decimal:
    return bid if side == Side.BUY else ask


def points_between(a: Decimal, b: Decimal, digits: int) -> int:
    """Distance in points (for SL/TP distance and slippage display)."""
    return int(abs(a - b).scaleb(digits).to_integral_value())


def validate_volume(lots: Decimal, spec: InstrumentSpec) -> str | None:
    if lots < spec.volume_min:
        return "VOLUME_TOO_SMALL"
    if lots > spec.volume_max:
        return "VOLUME_TOO_LARGE"
    if (lots - spec.volume_min) % spec.volume_step != 0:
        return "VOLUME_STEP"
    return None


# ------------------------------------------------------------------ margin
def margin_in_margin_ccy(spec: InstrumentSpec, lots: Decimal, price: Decimal, leverage: int) -> Decimal:
    if leverage < 1:
        raise ValueError("leverage must be >= 1")
    base = lots * spec.contract_size
    if spec.margin_calc_mode == MarginCalcMode.CFD:
        base *= price
    return base / Decimal(leverage) * spec.margin_rate


def margin_required(spec: InstrumentSpec, lots: Decimal, price: Decimal, leverage: int, account_ccy: str,
                    rates: RateSource) -> Decimal | None:
    """Margin in account currency (2 dp, half-even like all money), or None if the margin
    currency can't be converted right now (the caller must then refuse the order)."""
    m = convert(rates, margin_in_margin_ccy(spec, lots, price, leverage), spec.margin_currency, account_ccy)
    return None if m is None else q_money(m)


def notional_usd(spec: InstrumentSpec, lots: Decimal, price: Decimal, rates: RateSource) -> Decimal | None:
    """Exposure value in USD (for leverage tiers): lots * contract * price, in profit currency -> USD."""
    return convert(rates, lots * spec.contract_size * price, spec.profit_currency, "USD")


@dataclass(frozen=True, slots=True)
class LeverageTierRule:
    instrument_id: int | None  # None = all instruments
    notional_from_usd: Decimal
    max_leverage: int


def effective_leverage(account_leverage: int, tiers: Sequence[LeverageTierRule], instrument_id: int,
                       notional: Decimal) -> int:
    """min(account leverage, the tier for this notional). Instrument-specific tiers replace
    the all-instrument ones; the applicable tier is the highest threshold <= notional."""
    specific = [t for t in tiers if t.instrument_id == instrument_id]
    rules = specific or [t for t in tiers if t.instrument_id is None]
    applicable = [t for t in rules if t.notional_from_usd <= notional]
    if not applicable:
        return account_leverage
    tier = max(applicable, key=lambda t: t.notional_from_usd)
    return min(account_leverage, tier.max_leverage)


# ------------------------------------------------------------------ profit
def profit_in_profit_ccy(side: Side, lots: Decimal, contract_size: Decimal, price_open: Decimal,
                         price_close: Decimal) -> Decimal:
    diff = price_close - price_open if side == Side.BUY else price_open - price_close
    return diff * lots * contract_size


def profit_in_account_ccy(side: Side, lots: Decimal, spec: InstrumentSpec, price_open: Decimal,
                          price_close: Decimal, account_ccy: str, rates: RateSource) -> Decimal | None:
    p = convert(rates, profit_in_profit_ccy(side, lots, spec.contract_size, price_open, price_close),
                spec.profit_currency, account_ccy)
    return None if p is None else q_money(p)


def commission(per_lot: Decimal, lots: Decimal) -> Decimal:
    return q_money(per_lot * lots)


# ------------------------------------------------------------------ account state
def margin_level(equity: Decimal, margin: Decimal) -> Decimal | None:
    if margin <= 0:
        return None
    return q_money(equity / margin * HUNDRED)


def account_state(*, currency: str, balance: Decimal, credit: Decimal,
                  positions: Iterable[tuple[PositionView, InstrumentSpec, tuple[Decimal, Decimal] | None]],
                  rates: RateSource) -> AccountState:
    """`positions` yields (position, spec, (bid, ask) or None). Unpriceable positions are
    reported in `unpriced` and contribute no P&L, so check `complete` before acting."""
    floating = swap = margin = ZERO
    values: list[PositionValue] = []
    unpriced: list[str] = []
    for pos, spec, quote in positions:
        margin += pos.margin
        swap += pos.swap
        if quote is None:
            values.append(PositionValue(pos.ticket, None, None))
            unpriced.append(pos.symbol)
            continue
        px = close_price(pos.side, *quote)
        p = profit_in_account_ccy(pos.side, pos.volume, spec, pos.price_open, px, currency, rates)
        values.append(PositionValue(pos.ticket, px, p))
        if p is None:
            unpriced.append(pos.symbol)
        else:
            floating += p
    equity = balance + credit + floating + swap
    return AccountState(
        currency=currency, balance=balance, credit=credit, floating=floating, swap=swap, equity=equity,
        margin=margin, free_margin=equity - margin, margin_level=margin_level(equity, margin),
        positions=tuple(values), unpriced=tuple(sorted(set(unpriced))),
    )
