from datetime import UTC, date, datetime, time
from decimal import Decimal

import pytest

from app.finance.calc import PositionValue
from app.models.enums import Side, SwapMode
from app.risk.policy import (
    LimitRule,
    SessionWindow,
    applicable_limit,
    check_limits,
    last_rollover_day,
    liquidation_candidate,
    market_open,
    rollover_multiplier,
    swap_amount,
)

D = Decimal


# ------------------------------------------------------------------ limits
RULES = [LimitRule(None, None, max_open_positions=50), LimitRule(None, 7, max_position_lots=D("20")),
         LimitRule(1, None, max_position_lots=D("10")), LimitRule(1, 7, max_position_lots=D("5"))]


@pytest.mark.parametrize("group,inst,expected", [(1, 7, D("5")), (1, 8, D("10")), (2, 7, D("20")), (2, 8, None)])
def test_most_specific_limit_row_wins(group, inst, expected):
    rule = applicable_limit(RULES, group, inst)
    assert rule.max_position_lots == expected


def test_no_rules_no_limit():
    assert applicable_limit([], 1, 1) is None
    assert check_limits(None, side=Side.BUY, volume=D("999"), account_lots_on_instrument=D("0"),
                        account_open_positions=0, house_client_net_lots=None) is None


def _check(rule, **kw):
    base = dict(side=Side.BUY, volume=D("1"), account_lots_on_instrument=D("0"), account_open_positions=0,
                house_client_net_lots=D("0"))
    return check_limits(rule, **{**base, **kw})


def test_each_limit():
    assert _check(LimitRule(None, None, max_position_lots=D("2")), volume=D("2.01"))
    assert _check(LimitRule(None, None, max_account_gross_lots=D("5")), account_lots_on_instrument=D("4.5"))
    assert _check(LimitRule(None, None, max_open_positions=3), account_open_positions=3)
    assert _check(LimitRule(None, None, max_position_lots=D("2")), volume=D("2")) is None  # inclusive


def test_house_net_limit_blocks_growth_but_allows_reduction():
    rule = LimitRule(None, None, max_house_net_lots=D("100"))
    assert _check(rule, house_client_net_lots=D("99.5"), side=Side.BUY, volume=D("1"))  # 100.5 long
    assert _check(rule, house_client_net_lots=D("99.5"), side=Side.SELL, volume=D("1")) is None  # reduces
    assert _check(rule, house_client_net_lots=D("150"), side=Side.SELL, volume=D("10")) is None  # still over, but better


# ------------------------------------------------------------------ stop-out order
def test_largest_loser_first_only_among_live_positions():
    values = [PositionValue(1, D("1"), D("-50")), PositionValue(2, D("1"), D("-200")),
              PositionValue(3, D("1"), D("30")), PositionValue(4, D("1"), D("-900"))]
    margins = {1: D("100"), 2: D("100"), 3: D("100"), 4: D("100")}
    assert liquidation_candidate(values, margins, closable={1, 2, 3}) == 2  # 4 has no live price
    assert liquidation_candidate(values, margins, closable={3}) == 3  # no losers left: still close something
    assert liquidation_candidate(values, margins, closable=set()) is None


def test_tie_breaks_on_largest_margin():
    values = [PositionValue(1, D("1"), D("-10")), PositionValue(2, D("1"), D("-10"))]
    assert liquidation_candidate(values, {1: D("100"), 2: D("500")}, {1, 2}) == 2


# ------------------------------------------------------------------ swaps
@pytest.mark.parametrize("day,expected", [(date(2026, 11, 23), 1), (date(2026, 11, 25), 3),  # Wed = triple
                                          (date(2026, 11, 28), 0), (date(2026, 11, 29), 0)])  # weekend
def test_rollover_multiplier(day, expected):
    assert rollover_multiplier(day, triple_day=3) == expected


def test_swap_points_and_money_modes():
    pts = swap_amount(mode=SwapMode.POINTS, side=Side.BUY, lots=D("2"), swap_long=D("-7.5"), swap_short=D("2.1"),
                      point=D("0.00001"), contract_size=D("100000"))
    assert pts == D("-15.0")  # -7.5 pts * 0.00001 * 100,000 * 2 lots, profit currency
    assert swap_amount(mode=SwapMode.POINTS, side=Side.SELL, lots=D("1"), swap_long=D("-7.5"), swap_short=D("2.1"),
                       point=D("0.00001"), contract_size=D("100000")) == D("2.1")
    assert swap_amount(mode=SwapMode.MONEY_PER_LOT, side=Side.BUY, lots=D("0.5"), swap_long=D("-4"),
                       swap_short=D("1"), point=D("0.00001"), contract_size=D("100000")) == D("-2.0")
    assert swap_amount(mode=SwapMode.DISABLED, side=Side.BUY, lots=D("1"), swap_long=D("-4"), swap_short=D("1"),
                       point=D("1"), contract_size=D("1")) == 0


def test_last_rollover_day():
    assert last_rollover_day(datetime(2026, 11, 24, 21, 59, tzinfo=UTC), 22) == date(2026, 11, 23)
    assert last_rollover_day(datetime(2026, 11, 24, 22, 0, tzinfo=UTC), 22) == date(2026, 11, 24)


# ------------------------------------------------------------------ sessions
def test_market_sessions():
    weekdays = [SessionWindow(d, time(0, 0), time(23, 59, 59)) for d in range(1, 6)]
    assert market_open(weekdays, datetime(2026, 11, 25, 12, tzinfo=UTC))  # Wednesday
    assert not market_open(weekdays, datetime(2026, 11, 28, 12, tzinfo=UTC))  # Saturday
    assert market_open([], datetime(2026, 11, 28, 12, tzinfo=UTC))  # unconfigured = open
    gold = [SessionWindow(3, time(1, 0), time(22, 0))]
    assert not market_open(gold, datetime(2026, 11, 25, 0, 30, tzinfo=UTC))  # daily break
