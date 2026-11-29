from decimal import Decimal

from app.gateway.spike import SpikeFilter, SpikeVerdict
from tests.gateway_fakes import instrument

EURUSD = instrument(1, "EURUSD", 5, jump_pct="1", confirm=3)
NOW = 1_764_300_000_000
D = Decimal


def tick(f: SpikeFilter, bid: str, ask: str | None = None, *, refresh: bool = False, t: int = NOW,
         inst=EURUSD):
    return f.check(inst, D(bid), D(ask or bid), refresh=refresh, now_ms=t)


def test_first_tick_has_no_reference_and_is_accepted():
    d = tick(SpikeFilter(), "1.08000")
    assert d.verdict == SpikeVerdict.ACCEPT and d.reference is None


def test_normal_moves_accepted():
    f = SpikeFilter()
    tick(f, "1.08000")
    d = tick(f, "1.08900")  # 0.83 %
    assert d.verdict == SpikeVerdict.ACCEPT and d.publish and not f.is_held(1)


def test_jump_exactly_at_threshold_accepted():
    f = SpikeFilter()
    tick(f, "1.00000")
    assert tick(f, "1.01000").verdict == SpikeVerdict.ACCEPT  # exactly 1 %


def test_glitch_is_held_then_rejected_when_price_returns():
    f = SpikeFilter()
    tick(f, "1.08000")
    held = tick(f, "0.10800")  # broker glitch: -90 %
    assert held.verdict == SpikeVerdict.HOLD and not held.publish
    assert held.hold_started and f.is_held(1)
    back = tick(f, "1.08010")
    assert back.verdict == SpikeVerdict.ACCEPT and back.released
    assert back.rejected_level == D("0.10800") and not f.is_held(1)


def test_genuine_jump_confirmed_by_consecutive_ticks():
    f = SpikeFilter()
    tick(f, "1.08000")
    a = tick(f, "1.10000")  # +1.85 %
    b = tick(f, "1.10020")
    c = tick(f, "1.09990")
    assert [a.verdict, b.verdict, c.verdict] == [SpikeVerdict.HOLD, SpikeVerdict.HOLD, SpikeVerdict.CONFIRMED]
    assert a.hold_started and not b.hold_started
    assert c.released and c.publish and not f.is_held(1)
    # the new level is now the reference: small moves around it are normal
    assert tick(f, "1.10050").verdict == SpikeVerdict.ACCEPT


def test_refresh_items_never_confirm_a_hold():
    f = SpikeFilter()
    tick(f, "1.08000")
    tick(f, "0.10800")
    for _ in range(10):  # EA re-sending a stuck glitch price every second
        assert tick(f, "0.10800", refresh=True).verdict == SpikeVerdict.HOLD
    assert f.is_held(1)


def test_refresh_back_at_reference_releases_the_hold():
    f = SpikeFilter()
    tick(f, "1.08000")
    tick(f, "0.10800")
    d = tick(f, "1.08000", refresh=True)
    assert d.verdict == SpikeVerdict.ACCEPT and d.released and d.rejected_level == D("0.10800")


def test_hold_restarts_at_a_different_level():
    f = SpikeFilter()
    tick(f, "1.08000")
    tick(f, "1.20000")
    tick(f, "1.20010")  # 2 confirmations at 1.20
    d = tick(f, "0.90000")  # different suspicious level
    assert d.verdict == SpikeVerdict.HOLD and d.rejected_level == D("1.20000") and not d.hold_started
    tick(f, "0.90010")
    assert tick(f, "0.90005").verdict == SpikeVerdict.CONFIRMED  # needs a fresh 3


def test_hold_expires_after_quiet_time_and_confirmations_restart():
    f = SpikeFilter(hold_max_ms=5000)
    tick(f, "1.08000")
    tick(f, "1.20000", t=NOW)
    tick(f, "1.20010", t=NOW + 1000)  # 2 confirmations; last seen NOW+1000
    d = tick(f, "1.20020", t=NOW + 6001)  # 5.001 s quiet -> expired; same level, so no rejection
    assert d.verdict == SpikeVerdict.HOLD and d.rejected_level is None and not d.hold_started
    tick(f, "1.20015", t=NOW + 6100)
    assert tick(f, "1.20012", t=NOW + 6200).verdict == SpikeVerdict.CONFIRMED  # fresh 3


def test_genuine_jump_on_sparse_ticks_still_confirms():
    """Weekend open / quiet gold: one tick every 4 s must not stay held forever."""
    f = SpikeFilter(hold_max_ms=5000)
    tick(f, "1.08000")
    v = [tick(f, "1.10000", t=NOW + 4000 * i).verdict for i in (1, 2, 3)]
    assert v == [SpikeVerdict.HOLD, SpikeVerdict.HOLD, SpikeVerdict.CONFIRMED]


def test_refreshes_do_not_keep_a_hold_alive():
    f = SpikeFilter(hold_max_ms=5000)
    tick(f, "1.08000")
    tick(f, "1.20000", t=NOW)
    for i in range(1, 7):
        tick(f, "1.20000", refresh=True, t=NOW + 1000 * i)
    d = tick(f, "1.08010", t=NOW + 7000)
    assert d.verdict == SpikeVerdict.ACCEPT and d.rejected_level == D("1.20000")


def test_expired_level_that_does_not_return_is_reported_rejected():
    f = SpikeFilter(hold_max_ms=5000)
    tick(f, "1.08000")
    tick(f, "1.20000", t=NOW)
    d = tick(f, "0.90000", t=NOW + 6000)
    assert d.verdict == SpikeVerdict.HOLD and d.rejected_level == D("1.20000")


def test_confirm_ticks_one_disables_holding():
    inst = instrument(2, "X", 5, jump_pct="1", confirm=1)
    f = SpikeFilter()
    tick(f, "1.08000", inst=inst)
    d = tick(f, "1.50000", inst=inst)
    assert d.verdict == SpikeVerdict.CONFIRMED and not d.released and not f.is_held(2)


def test_per_instrument_threshold():
    gold = instrument(3, "XAUUSD", 2, jump_pct="2")
    f = SpikeFilter()
    tick(f, "2650.00", inst=gold)
    assert tick(f, "2690.00", inst=gold).verdict == SpikeVerdict.ACCEPT  # 1.5 %: fine for gold
    assert tick(f, "2760.00", inst=gold).verdict == SpikeVerdict.HOLD  # 2.6 %


def test_spread_blowout_with_unchanged_mid_is_held():
    """bid -50 %, ask +50 %: mid unchanged, but every BUY SL (on bid) and SELL SL (on ask)
    would fire. Each side is checked on its own."""
    f = SpikeFilter()
    tick(f, "1.08000", "1.08002")
    d = tick(f, "0.54001", "1.62001")
    assert d.verdict == SpikeVerdict.HOLD and d.jump_pct > 49


def test_one_sided_move_beyond_threshold_is_held():
    f = SpikeFilter()
    tick(f, "1.00000", "1.00000")
    assert tick(f, "0.98500", "1.00000").verdict == SpikeVerdict.HOLD  # bid alone -1.5 %


def test_normal_spread_widening_accepted():
    f = SpikeFilter()
    tick(f, "1.08000", "1.08005")  # 0.5 pip
    assert tick(f, "1.07900", "1.08100").verdict == SpikeVerdict.ACCEPT  # 20 pips at rollover


def test_seeded_reference_catches_a_bad_first_tick():
    f = SpikeFilter()
    f.seed(1, D("1.08000"), D("1.08002"))
    assert tick(f, "0.10800", "0.10802").verdict == SpikeVerdict.HOLD


def test_seed_does_not_override_a_live_reference():
    f = SpikeFilter()
    tick(f, "1.08000")
    f.seed(1, D("0.50000"), D("0.50000"))
    assert tick(f, "1.08010").verdict == SpikeVerdict.ACCEPT


async def test_gateway_startup_seeds_from_redis_quotes():
    from app.gateway.__main__ import seed_spike_reference

    class FakeRedis:
        async def hgetall(self, key):
            return {b"bid": b"1.08000", b"ask": b"1.08002"} if key == "kt5:quote:EURUSD" else {}

    f = SpikeFilter()
    assert await seed_spike_reference(f, [EURUSD, instrument(9, "NEW", 5)], FakeRedis()) == 1
    assert tick(f, "0.10800", "0.10802").verdict == SpikeVerdict.HOLD


def test_instruments_are_independent():
    gbp = instrument(4, "GBPUSD", 5)
    f = SpikeFilter()
    tick(f, "1.08000")
    tick(f, "1.26000", inst=gbp)
    tick(f, "0.10800")
    assert f.is_held(1) and not f.is_held(4)
    assert tick(f, "1.26100", inst=gbp).verdict == SpikeVerdict.ACCEPT
