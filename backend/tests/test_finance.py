from decimal import Decimal

import pytest

from app.finance.calc import (
    InstrumentSpec,
    LeverageTierRule,
    PositionView,
    account_state,
    close_price,
    commission,
    effective_leverage,
    margin_level,
    margin_required,
    notional_usd,
    open_price,
    points_between,
    profit_in_account_ccy,
    profit_in_profit_ccy,
    validate_volume,
)
from app.finance.fx import LiveRates, StaticRates, convert, rate
from app.finance.money import MoneyError, parse_amount, q_money
from app.models.enums import MarginCalcMode, Side

D = Decimal
RATES = StaticRates({("EUR", "USD"): D("1.08"), ("USD", "JPY"): D("150.5"), ("GBP", "USD"): D("1.26"),
                     ("XAU", "USD"): D("2650")})


def spec(symbol: str, digits: int, contract: str, mode=MarginCalcMode.FOREX, margin_ccy="USD",
         profit_ccy="USD", iid: int = 1) -> InstrumentSpec:
    return InstrumentSpec(iid, symbol, digits, D(contract), mode, D("1"), margin_ccy, profit_ccy)


EURUSD = spec("EURUSD", 5, "100000", margin_ccy="EUR")
USDJPY = spec("USDJPY", 3, "100000", margin_ccy="USD", profit_ccy="JPY", iid=2)
XAUUSD = spec("XAUUSD", 2, "100", mode=MarginCalcMode.CFD, iid=3)


# ------------------------------------------------------------------ money
@pytest.mark.parametrize("raw,expected", [("0.125", "0.12"), ("0.135", "0.14"), ("-0.125", "-0.12"),
                                          ("2.675", "2.68"), ("1.005", "1.00")])
def test_money_rounds_half_even(raw, expected):
    assert q_money(D(raw)) == D(expected)


def test_parse_amount_accepts_exact_amounts():
    assert parse_amount("10") == D("10.00") and parse_amount(D("0.01")) == D("0.01")


@pytest.mark.parametrize("bad", ["10.005", "0", "-5", "abc", "NaN", "Infinity", "1e16", "1e30",
                                 "1000000000000.01"])
def test_parse_amount_rejects_instead_of_rounding(bad):
    with pytest.raises(MoneyError):
        parse_amount(bad)


# ------------------------------------------------------------------ fx
def test_rates_direct_inverse_and_cross():
    assert rate(RATES, "EUR", "USD") == D("1.08")
    assert rate(RATES, "JPY", "USD") == D(1) / D("150.5")
    assert rate(RATES, "EUR", "JPY") == D("1.08") * D("150.5")  # via USD
    assert rate(RATES, "USD", "USD") == 1


def test_usc_is_usd_times_100():
    assert convert(RATES, D("10"), "USD", "USC") == D("1000")
    assert convert(RATES, D("1000"), "USC", "USD") == D("10")
    assert convert(RATES, D("1"), "EUR", "USC") == D("108.00")


def test_missing_rate_is_none_never_a_guess():
    assert rate(RATES, "CHF", "USD") is None
    assert convert(StaticRates({}), D("1"), "JPY", "USD") is None


def test_live_rates_refuse_stale_conversion_quotes_unless_display():
    from app.market.quote import QuoteStatus

    class Q:
        bid, ask, status = D("150.000"), D("150.010"), QuoteStatus.STALE

    pairs = {("USD", "JPY"): "USDJPY"}
    assert LiveRates(lambda s: Q(), pairs).mid("USD", "JPY") is None  # execution: no hours-old rates
    assert LiveRates(lambda s: Q(), pairs, allow_stale=True).mid("USD", "JPY") == D("150.005")  # display


def test_largest_allowed_amount_fits_a_cent_account_column():
    from app.finance.money import MAX_AMOUNT

    assert parse_amount(str(MAX_AMOUNT)) * 100 < D("1e16")  # NUMERIC(18, 2)


def test_live_rates_use_raw_mid_from_cache():
    class Q:
        bid, ask = D("1.08000"), D("1.08004")

    live = LiveRates(lambda s: Q() if s == "EURUSD" else None, {("EUR", "USD"): "EURUSD"})
    assert live.mid("EUR", "USD") == D("1.08002") and live.mid("GBP", "USD") is None


# ------------------------------------------------------------------ prices / volume
def test_buy_opens_at_ask_and_closes_at_bid():
    assert open_price(Side.BUY, D("1.1"), D("1.2")) == D("1.2") and close_price(Side.BUY, D("1.1"), D("1.2")) == D("1.1")
    assert open_price(Side.SELL, D("1.1"), D("1.2")) == D("1.1") and close_price(Side.SELL, D("1.1"), D("1.2")) == D("1.2")


def test_points_between():
    assert points_between(D("1.08000"), D("1.08125"), 5) == 125
    assert points_between(D("150.500"), D("150.000"), 3) == 500


@pytest.mark.parametrize("lots,err", [("0.005", "VOLUME_TOO_SMALL"), ("100.01", "VOLUME_TOO_LARGE"),
                                      ("0.015", "VOLUME_STEP"), ("0.07", None), ("1", None), ("100", None)])
def test_volume_rules(lots, err):
    assert validate_volume(D(lots), EURUSD) == err


# ------------------------------------------------------------------ margin
def test_forex_margin_in_margin_currency_converted():
    assert margin_required(EURUSD, D("1"), D("1.08"), 100, "USD", RATES) == D("1080.00")  # 1000 EUR
    assert margin_required(EURUSD, D("1"), D("1.08"), 100, "USC", RATES) == D("108000.00")  # cent account
    assert margin_required(USDJPY, D("0.5"), D("150.5"), 500, "USD", RATES) == D("100.00")


def test_cfd_margin_uses_price():
    assert margin_required(XAUUSD, D("1"), D("2650.00"), 100, "USD", RATES) == D("2650.00")


def test_margin_none_when_conversion_unavailable():
    chf = spec("USDCHF", 5, "100000", margin_ccy="CHF", profit_ccy="CHF")
    assert margin_required(chf, D("1"), D("0.88"), 100, "USD", RATES) is None


def test_notional_usd():
    assert notional_usd(EURUSD, D("2"), D("1.08"), RATES) == D("216000.00")
    assert notional_usd(USDJPY, D("1"), D("150.5"), RATES) == D("100000")


# ------------------------------------------------------------------ profit
def test_profit_signs_and_conversion():
    assert profit_in_profit_ccy(Side.BUY, D("1"), D("100000"), D("1.08000"), D("1.08100")) == D("100.00000")
    assert profit_in_profit_ccy(Side.SELL, D("1"), D("100000"), D("1.08000"), D("1.08100")) == D("-100.00000")
    # 0.5 JPY * 100,000 = 50,000 JPY at 150.5 = 332.2259... USD
    assert profit_in_account_ccy(Side.BUY, D("1"), USDJPY, D("150.000"), D("150.500"), "USD", RATES) == D("332.23")
    assert profit_in_account_ccy(Side.BUY, D("1"), XAUUSD, D("2650.00"), D("2660.00"), "USD", RATES) == D("1000.00")
    assert profit_in_account_ccy(Side.BUY, D("1"), EURUSD, D("1.08000"), D("1.08100"), "USC", RATES) == D("10000.00")


def test_commission():
    assert commission(D("3.50"), D("0.33")) == D("1.16")  # 1.155 -> half-even


# ------------------------------------------------------------------ leverage tiers
TIERS = [LeverageTierRule(None, D("0"), 500), LeverageTierRule(None, D("1000000"), 200),
         LeverageTierRule(None, D("5000000"), 100), LeverageTierRule(3, D("0"), 50)]


@pytest.mark.parametrize("acct_lev,iid,notional,expected", [
    (500, 1, "999999", 500), (500, 1, "1000000", 200), (500, 1, "7000000", 100),
    (100, 1, "2000000", 100),  # account leverage is a ceiling
    (500, 3, "10", 50),  # instrument-specific tiers replace the global ones
])
def test_effective_leverage(acct_lev, iid, notional, expected):
    assert effective_leverage(acct_lev, TIERS, iid, D(notional)) == expected


def test_no_tiers_means_account_leverage():
    assert effective_leverage(300, [], 1, D("1e9")) == 300


# ------------------------------------------------------------------ account state
def _pos(ticket=1, side=Side.BUY, vol="1", open_="1.08000", margin="1080.00", swap="0", symbol="EURUSD"):
    return PositionView(ticket, symbol, side, D(vol), D(open_), D(margin), D(swap))


def test_state_without_positions():
    st = account_state(currency="USD", balance=D("1000.00"), credit=D("50.00"), positions=[], rates=RATES)
    assert (st.equity, st.margin, st.free_margin, st.margin_level, st.complete) == (D("1050.00"), 0, D("1050.00"), None, True)


def test_state_with_a_losing_position():
    st = account_state(currency="USD", balance=D("1000.00"), credit=D("50.00"), rates=RATES,
                       positions=[(_pos(swap="-2.50"), EURUSD, (D("1.07900"), D("1.07902")))])
    assert st.floating == D("-100.00") and st.swap == D("-2.50")
    assert st.equity == D("947.50")  # 1000 + 50 - 100 - 2.50; commission is NOT re-added
    assert st.free_margin == D("-132.50") and st.margin_level == D("87.73")
    assert st.positions[0].price_current == D("1.07900")  # BUY valued at bid


def test_hedged_positions_value_independently():
    st = account_state(currency="USD", balance=D("1000"), credit=D("0"), rates=RATES, positions=[
        (_pos(1, Side.BUY), EURUSD, (D("1.08100"), D("1.08102"))),
        (_pos(2, Side.SELL, open_="1.08000"), EURUSD, (D("1.08100"), D("1.08102")))])
    assert [v.profit for v in st.positions] == [D("100.00"), D("-102.00")]  # SELL closes at ask
    assert st.margin == D("2160.00")


def test_unpriced_position_makes_state_incomplete():
    st = account_state(currency="USD", balance=D("1000"), credit=D("0"), rates=RATES,
                       positions=[(_pos(), EURUSD, None)])
    assert not st.complete and st.unpriced == ("EURUSD",) and st.positions[0].profit is None


def test_margin_level_handles_zero_and_rounds():
    assert margin_level(D("100"), D("0")) is None
    assert margin_level(D("1000"), D("3")) == D("33333.33")
