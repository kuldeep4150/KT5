from decimal import Decimal

import pytest

from app.market.cache import QuoteCache
from app.market.prices import PriceRejection, PriceService
from app.market.pricing import apply_markup
from app.market.quote import QuoteStatus
from tests.market_fakes import NOW, STD, VIP, raw, sp, table, tick_msg

D = Decimal


# ------------------------------------------------------------------ markup
def test_even_markup_split_evenly():
    p = apply_markup(raw(bid="1.08000", ask="1.08002"), sp("EURUSD", markup=10))
    assert (p.bid, p.ask, p.spread_points) == (D("1.07995"), D("1.08007"), 12)


def test_odd_markup_extra_point_on_ask():
    p = apply_markup(raw(bid="1.08000", ask="1.08002"), sp("EURUSD", markup=3))
    assert (p.bid, p.ask) == (D("1.07999"), D("1.08004"))


def test_zero_markup_is_raw():
    p = apply_markup(raw(), sp("EURUSD"))
    assert (p.bid, p.ask, p.spread_points) == (D("1.08000"), D("1.08002"), 2)


def test_min_spread_widens_around_mid():
    p = apply_markup(raw(bid="1.08000", ask="1.08001"), sp("EURUSD", min_spread=8))
    assert (p.bid, p.ask, p.spread_points) == (D("1.07997"), D("1.08005"), 8)


def test_min_spread_not_applied_when_already_wide():
    p = apply_markup(raw(bid="1.08000", ask="1.08020"), sp("EURUSD", min_spread=8))
    assert p.spread_points == 20


def test_jpy_three_digits_and_high_low_shift_with_bid():
    q = raw("USDJPY", bid="151.500", ask="151.510", high="152.000", low="150.000")
    p = apply_markup(q, sp("USDJPY", digits=3, markup=6))
    assert (p.bid, p.ask) == (D("151.497"), D("151.513"))
    assert (p.high, p.low) == (D("151.997"), D("149.997"))


def test_results_stay_on_grid_and_decimal():
    p = apply_markup(raw(bid="1.08000", ask="1.08002"), sp("EURUSD", markup=7, min_spread=13))
    for v in (p.bid, p.ask):
        assert isinstance(v, Decimal) and v.as_tuple().exponent == -5


def test_off_grid_price_rejected():
    with pytest.raises(ValueError, match="grid"):
        apply_markup(raw(bid="1.080001", ask="1.08002"), sp("EURUSD"))


def test_client_format_uses_strings():
    e = apply_markup(raw(), sp("EURUSD", markup=10)).to_client()
    assert e == {"s": "EURUSD", "b": "1.07995", "a": "1.08007", "h": None, "l": None, "sp": 12,
                 "t": NOW, "st": "OK"}


def test_group_overrides_and_order():
    t = table()
    assert t.get(STD, "EURUSD").markup_points == 10 and t.get(VIP, "EURUSD").markup_points == 0
    assert [p.symbol for p in t.symbols(STD)] == ["EURUSD", "GBPUSD", "USDJPY"]
    assert [p.symbol for p in t.symbols(VIP)] == ["EURUSD"]  # GBPUSD disabled for VIP
    assert t.group_id("VIP") == VIP and t.group_id("nope") is None


# ------------------------------------------------------------------ execution gate
class Clock:
    def __init__(self, t: int = 0) -> None:
        self.t = t

    def __call__(self) -> int:
        return self.t


def _svc(clock: Clock | None = None):
    cache = QuoteCache(clock_ms=clock or Clock())
    cache.connected = True
    return cache, PriceService(cache, table)


def test_executable_returns_group_price():
    cache, svc = _svc()
    cache.apply_tick(tick_msg())
    r = svc.executable(STD, "EURUSD")
    assert r.ok and (r.quote.bid, r.quote.ask) == (D("1.07995"), D("1.08007"))
    assert svc.executable(VIP, "EURUSD").quote.ask == D("1.08002")  # same feed, different group price


@pytest.mark.parametrize("setup,group,symbol,expected", [
    (lambda c: None, STD, "XAUUSD", PriceRejection.UNKNOWN_SYMBOL),
    (lambda c: c.apply_tick(tick_msg("GBPUSD", "1.26000", "1.26002")), VIP, "GBPUSD",
     PriceRejection.SYMBOL_DISABLED),
    (lambda c: None, STD, "EURUSD", PriceRejection.NO_PRICE),
    (lambda c: (c.apply_tick(tick_msg()), c.apply_status("EURUSD", QuoteStatus.SUSPECT)), STD, "EURUSD",
     PriceRejection.PRICE_SUSPECT),
    (lambda c: (c.apply_tick(tick_msg()), c.apply_status("EURUSD", QuoteStatus.STALE)), STD, "EURUSD",
     PriceRejection.PRICE_STALE),
    (lambda c: (c.apply_tick(tick_msg()), setattr(c, "connected", False)), STD, "EURUSD",
     PriceRejection.PRICE_STALE),
])
def test_executable_rejections(setup, group, symbol, expected):
    cache, svc = _svc()
    setup(cache)
    r = svc.executable(group, symbol)
    assert not r.ok and r.rejection == expected and r.quote is None


def test_executable_checks_age_even_when_status_says_ok():
    """A silently dead subscription leaves status OK forever: age must still block it."""
    clock = Clock()
    cache, svc = _svc(clock)
    cache.apply_tick(tick_msg(r=NOW))
    clock.t += 3001
    assert svc.executable(STD, "EURUSD").rejection == PriceRejection.PRICE_STALE


def test_keepalive_keeps_quiet_symbol_executable():
    clock = Clock()
    cache, svc = _svc(clock)
    cache.apply_tick(tick_msg(r=NOW))
    clock.t += 2500
    cache.apply_keepalive(["EURUSD"], NOW + 2500)
    clock.t += 2500
    assert svc.executable(STD, "EURUSD").ok


def test_age_uses_local_clock_not_gateway_timestamps():
    """Gateway host clock 5 s ahead: its stamps must not make a frozen quote look fresh."""
    clock = Clock()
    cache, svc = _svc(clock)
    cache.apply_tick(tick_msg(r=NOW + 5000))
    clock.t += 3001
    assert svc.executable(STD, "EURUSD").rejection == PriceRejection.PRICE_STALE


def test_unpriceable_quote_is_a_rejection_not_an_exception():
    """e.g. instrument digits changed 5 -> 3 while 5-digit quotes are cached."""
    from app.market.pricing import PricingTable

    bad = PricingTable({STD: {"EURUSD": sp("EURUSD", digits=3)}}, {"STANDARD-USD": STD})
    cache = QuoteCache(clock_ms=Clock())
    cache.connected = True
    cache.apply_tick(tick_msg(bid="1.08123", ask="1.08125"))
    svc = PriceService(cache, lambda: bad)
    assert svc.executable(STD, "EURUSD").rejection == PriceRejection.PRICING_ERROR
    assert svc.display(STD, "EURUSD") is None
