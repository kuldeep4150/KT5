from decimal import Decimal

import pytest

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
from app.models.enums import OrderType, Side, TradeReason

D = Decimal
BID, ASK = D("1.08000"), D("1.08010")
ZERO = D("0")
STOPS = D("0.00010")  # 10 points


def test_side_of():
    assert {t: side_of(t) for t in OrderType} == {
        OrderType.BUY: Side.BUY, OrderType.BUY_LIMIT: Side.BUY, OrderType.BUY_STOP: Side.BUY,
        OrderType.SELL: Side.SELL, OrderType.SELL_LIMIT: Side.SELL, OrderType.SELL_STOP: Side.SELL}


def test_on_grid():
    assert on_grid(D("1.08000"), 5) and on_grid(D("1.08"), 5) and not on_grid(D("1.080001"), 5)


@pytest.mark.parametrize("side,sl,tp,expected", [
    (Side.BUY, "1.07980", "1.08020", None),
    (Side.BUY, "1.07995", None, "INVALID_SL"),  # within 10 points of bid 1.08000
    (Side.BUY, "1.08100", None, "INVALID_SL"),  # SL above the market for a BUY
    (Side.BUY, None, "1.08005", "INVALID_TP"),
    (Side.SELL, "1.08030", "1.07990", None),
    (Side.SELL, "1.08015", None, "INVALID_SL"),  # within 10 points of ask 1.08010
    (Side.SELL, None, "1.08100", "INVALID_TP"),  # TP above the market for a SELL
    (Side.BUY, None, None, None),
])
def test_check_stops(side, sl, tp, expected):
    ref = BID if side == Side.BUY else ASK
    assert check_stops(side, D(sl) if sl else None, D(tp) if tp else None, ref, STOPS) == expected


@pytest.mark.parametrize("otype,price,ok", [
    (OrderType.BUY_LIMIT, "1.07900", True), (OrderType.BUY_LIMIT, "1.08005", False),  # above ask-stops
    (OrderType.SELL_LIMIT, "1.08100", True), (OrderType.SELL_LIMIT, "1.08005", False),
    (OrderType.BUY_STOP, "1.08100", True), (OrderType.BUY_STOP, "1.07900", False),
    (OrderType.SELL_STOP, "1.07900", True), (OrderType.SELL_STOP, "1.08100", False),
])
def test_pending_prices_limits_better_stops_worse(otype, price, ok):
    assert (check_pending_price(otype, D(price), BID, ASK, STOPS) is None) == ok


def test_market_types_are_not_pending():
    assert check_pending_price(OrderType.BUY, D("1"), BID, ASK, ZERO) == "INVALID_ORDER_TYPE"


@pytest.mark.parametrize("otype,price,bid,ask,hit", [
    (OrderType.BUY_LIMIT, "1.07900", "1.07890", "1.07900", True),  # buys watch the ask
    (OrderType.BUY_LIMIT, "1.07900", "1.07899", "1.07901", False),
    (OrderType.SELL_LIMIT, "1.08100", "1.08100", "1.08110", True),  # sells watch the bid
    (OrderType.BUY_STOP, "1.08100", "1.08095", "1.08100", True),
    (OrderType.SELL_STOP, "1.07900", "1.07900", "1.07910", True),
    (OrderType.SELL_STOP, "1.07900", "1.07901", "1.07890", False),  # ask below doesn't trigger a sell
])
def test_pending_triggered(otype, price, bid, ask, hit):
    assert pending_triggered(otype, D(price), D(bid), D(ask)) == hit


@pytest.mark.parametrize("side,sl,tp,bid,ask,expected", [
    (Side.BUY, "1.07900", "1.08100", "1.07900", "1.07910", TradeReason.SL),  # BUY on bid
    (Side.BUY, "1.07900", "1.08100", "1.08100", "1.08110", TradeReason.TP),
    (Side.BUY, "1.07900", None, "1.07905", "1.07895", None),  # ask below SL doesn't matter for a BUY
    (Side.SELL, "1.08100", "1.07900", "1.08090", "1.08100", TradeReason.SL),  # SELL on ask
    (Side.SELL, "1.08100", "1.07900", "1.07890", "1.07900", TradeReason.TP),
    (Side.BUY, None, None, "1", "1", None),
])
def test_stop_hit(side, sl, tp, bid, ask, expected):
    assert stop_hit(side, D(sl) if sl else None, D(tp) if tp else None, D(bid), D(ask)) == expected


def test_slippage_sign_is_adverse_positive():
    assert slippage_points(Side.BUY, D("1.08000"), D("1.08010"), 5) == 10  # paid more
    assert slippage_points(Side.BUY, D("1.08000"), D("1.07990"), 5) == -10  # price improvement
    assert slippage_points(Side.SELL, D("1.08000"), D("1.07990"), 5) == 10  # received less


def test_freeze_level():
    assert within_freeze(D("1.08005"), D("1.08000"), D("0.00010"))
    assert not within_freeze(D("1.08020"), D("1.08000"), D("0.00010"))
    assert not within_freeze(D("1.08005"), D("1.08000"), ZERO)  # no freeze level configured
    assert not within_freeze(None, D("1.08000"), D("0.00010"))
