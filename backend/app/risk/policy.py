"""Pure risk rules (no IO): exposure limits, liquidation order, swap amounts, sessions."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal

from app.finance.calc import PositionValue
from app.models.enums import Side, SwapMode


# ------------------------------------------------------------------ exposure limits
@dataclass(frozen=True, slots=True)
class LimitRule:
    group_id: int | None  # None = all groups
    instrument_id: int | None  # None = all instruments
    max_position_lots: Decimal | None = None
    max_account_gross_lots: Decimal | None = None
    max_open_positions: int | None = None
    max_house_net_lots: Decimal | None = None


def applicable_limit(rules: Iterable[LimitRule], group_id: int, instrument_id: int) -> LimitRule | None:
    """The MOST SPECIFIC matching row wins, as a whole:
    (group, instrument) > (group, any) > (any, instrument) > (any, any)."""
    best: tuple[int, LimitRule] | None = None
    for r in rules:
        if r.group_id not in (None, group_id) or r.instrument_id not in (None, instrument_id):
            continue
        score = (2 if r.group_id is not None else 0) + (1 if r.instrument_id is not None else 0)
        if best is None or score > best[0]:
            best = (score, r)
    return best[1] if best else None


def check_limits(rule: LimitRule | None, *, side: Side, volume: Decimal, account_lots_on_instrument: Decimal,
                 account_open_positions: int, house_client_net_lots: Decimal | None,
                 lot_multiplier: Decimal = Decimal(1)) -> str | None:
    """Per-account limits are in the account's own lots; the house limit and `house_client_net_lots`
    are in standard lots (`lot_multiplier` converts this order).
    `house_client_net_lots` = clients' BUY lots - SELL lots on the instrument (the B-book is
    the opposite). A new order may not push |net| beyond the limit, but orders that REDUCE the
    house's exposure are always allowed."""
    if rule is None:
        return None
    if rule.max_position_lots is not None and volume > rule.max_position_lots:
        return f"position size {volume} exceeds the {rule.max_position_lots} lot limit"
    if rule.max_account_gross_lots is not None and account_lots_on_instrument + volume > rule.max_account_gross_lots:
        return f"account exposure would exceed {rule.max_account_gross_lots} lots on this symbol"
    if rule.max_open_positions is not None and account_open_positions + 1 > rule.max_open_positions:
        return f"at most {rule.max_open_positions} open positions"
    if rule.max_house_net_lots is not None and house_client_net_lots is not None:
        standard = volume * lot_multiplier
        after = house_client_net_lots + (standard if side == Side.BUY else -standard)
        if abs(after) > rule.max_house_net_lots and abs(after) > abs(house_client_net_lots):
            return "house exposure limit reached for this symbol"
    return None


# ------------------------------------------------------------------ stop-out
def liquidation_candidate(values: Sequence[PositionValue], margins: dict[int, Decimal],
                          closable: set[int]) -> int | None:
    """Largest LOSING position first (most negative floating P&L); ties and an account with no
    losers fall back to the largest margin. Only positions with a live price (`closable`) qualify."""
    pool = [v for v in values if v.ticket in closable and v.profit is not None]
    if not pool:
        return None
    return min(pool, key=lambda v: (v.profit, -margins.get(v.ticket, Decimal(0)), v.ticket)).ticket


# ------------------------------------------------------------------ swaps
def rollover_instant(day: date, hour_utc: int) -> datetime:
    return datetime.combine(day, time(hour_utc), tzinfo=UTC)


def rollover_multiplier(day: date, triple_day: int) -> int:
    """Swap days charged at the rollover that starts on `day` (ISO weekday 1=Mon).
    With a triple day: no rollover on Sat/Sun, the triple day carries the weekend (3 days).
    `triple_day` 0: every night of the week counts once."""
    if triple_day == 0:
        return 1
    wd = day.isoweekday()
    if wd >= 6:
        return 0
    return 3 if wd == triple_day else 1


def swap_amount(*, mode: SwapMode, side: Side, lots: Decimal, swap_long: Decimal, swap_short: Decimal,
                point: Decimal, contract_size: Decimal) -> Decimal:
    """One day's swap, signed from the client's view (positive = client is paid).
    POINTS: points * point * contract * lots, in the instrument's PROFIT currency.
    MONEY_PER_LOT: value * lots, in the ACCOUNT currency."""
    rate = swap_long if side == Side.BUY else swap_short
    if mode == SwapMode.DISABLED or rate == 0:
        return Decimal(0)
    if mode == SwapMode.POINTS:
        return rate * point * contract_size * lots
    return rate * lots


def last_rollover_day(now: datetime, hour_utc: int) -> date:
    """The most recent day whose rollover instant has passed."""
    today = now.astimezone(UTC).date()
    return today if now >= rollover_instant(today, hour_utc) else today - timedelta(days=1)


# ------------------------------------------------------------------ trading sessions
@dataclass(frozen=True, slots=True)
class SessionWindow:
    day_of_week: int  # ISO 1=Mon..7=Sun, UTC
    open_time: time
    close_time: time


def market_open(windows: Sequence[SessionWindow], now: datetime) -> bool:
    """No windows configured = always open (quote staleness still applies)."""
    if not windows:
        return True
    now = now.astimezone(UTC)
    t = now.time()
    return any(w.day_of_week == now.isoweekday() and w.open_time <= t < w.close_time for w in windows)
