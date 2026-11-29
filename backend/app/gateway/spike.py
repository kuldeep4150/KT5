"""Price-spike filter (pure logic, no IO).

A well-formed but wrong tick (a broker glitch printing EURUSD at 0.1081) would
trigger SL/TP and stop-outs in a B-book. A plain threshold is not enough
either: if it rejected a genuine large move and never adapted, the symbol
would freeze at the old price. So:

* jump = the larger of the BID move and the ASK move vs the reference (last
  accepted bid/ask), in %. Each side is checked separately: a spread blow-out
  (bid -50 %, ask +50 %) leaves the mid unchanged but would still fire every
  BUY stop-loss (evaluated on bid) and every SELL stop-loss (on ask).
* jump <= max_tick_jump_pct          -> ACCEPT (reference moves).
* jump  > max_tick_jump_pct          -> HOLD: not published, symbol SUSPECT.
    - later ticks near the held level count as confirmations; after
      `spike_confirm_ticks` real (non-refresh) ticks      -> CONFIRMED
      (the latest tick is published, reference moves to the new level).
    - a tick back near the reference                     -> ACCEPT, and the
      held level is reported as REJECTED (it was a glitch).
    - a tick at yet another level restarts the hold at that level.
    - a hold with no consistent real tick for `hold_max_ms` expires. Expiry
      is measured from the LAST consistent tick, not from the hold's start,
      so a genuine move on sparse ticks (weekend open, quiet gold) still
      confirms; confirmations restart after an expiry.
* Refresh items never count as confirmations and never keep a hold alive:
  the EA re-sending a stuck glitch price every second must not confirm it.
* The reference survives bridge reconnects, so a weekend gap or a long
  outage must be confirmed like any other jump. On gateway start the
  reference is seeded from the last quote in Redis (`seed`); only if there is
  none is the very first tick accepted without comparison.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum

from app.gateway.registry import InstrumentInfo

_HUNDRED = Decimal(100)
_TWO = Decimal(2)


class SpikeVerdict(StrEnum):
    ACCEPT = "ACCEPT"
    HOLD = "HOLD"
    CONFIRMED = "CONFIRMED"


@dataclass(frozen=True, slots=True)
class SpikeDecision:
    verdict: SpikeVerdict
    jump_pct: Decimal  # larger side move vs the reference before this tick
    reference: Decimal | None  # reference MID before this tick (for reporting)
    hold_started: bool = False  # this tick began a new hold (emit SPIKE_HELD)
    rejected_level: Decimal | None = None  # MID of a held level this tick abandoned (SPIKE_REJECTED)
    released: bool = False  # the symbol was held before this tick and no longer is

    @property
    def publish(self) -> bool:
        return self.verdict != SpikeVerdict.HOLD


@dataclass(slots=True)
class _State:
    ref_bid: Decimal | None = None
    ref_ask: Decimal | None = None
    held_bid: Decimal | None = None
    held_ask: Decimal | None = None
    last_seen_ms: int = 0  # last real tick consistent with the held level
    confirmations: int = 0


def _jump(bid: Decimal, ask: Decimal, ref_bid: Decimal, ref_ask: Decimal) -> Decimal:
    return max(abs(bid - ref_bid) / ref_bid, abs(ask - ref_ask) / ref_ask) * _HUNDRED


def _mid(bid: Decimal, ask: Decimal) -> Decimal:
    return (bid + ask) / _TWO


class SpikeFilter:
    def __init__(self, hold_max_ms: int = 5000) -> None:
        self.hold_max_ms = hold_max_ms
        self._s: dict[int, _State] = {}

    def seed(self, instrument_id: int, bid: Decimal, ask: Decimal) -> None:
        """Set the reference (e.g. from the last Redis quote) if none exists yet."""
        st = self._s.setdefault(instrument_id, _State())
        if st.ref_bid is None and bid > 0 and ask > 0:
            st.ref_bid, st.ref_ask = bid, ask

    def is_held(self, instrument_id: int) -> bool:
        st = self._s.get(instrument_id)
        return st is not None and st.held_bid is not None

    def check(self, inst: InstrumentInfo, bid: Decimal, ask: Decimal, *, refresh: bool,
              now_ms: int) -> SpikeDecision:
        st = self._s.setdefault(inst.id, _State())
        if st.ref_bid is None or st.ref_ask is None:
            st.ref_bid, st.ref_ask = bid, ask
            return SpikeDecision(SpikeVerdict.ACCEPT, Decimal(0), None)

        threshold = inst.max_tick_jump_pct
        ref_mid = _mid(st.ref_bid, st.ref_ask)
        was_held = st.held_bid is not None

        expired: tuple[Decimal, Decimal] | None = None
        if was_held and now_ms - st.last_seen_ms > self.hold_max_ms:
            expired = (st.held_bid, st.held_ask)  # type: ignore[assignment]
            self._clear_hold(st)

        jump = _jump(bid, ask, st.ref_bid, st.ref_ask)

        if jump <= threshold:
            abandoned = self._held_pair(st) or expired
            self._clear_hold(st)
            st.ref_bid, st.ref_ask = bid, ask
            return SpikeDecision(SpikeVerdict.ACCEPT, jump, ref_mid,
                                 rejected_level=_mid(*abandoned) if abandoned else None,
                                 released=was_held)

        held = self._held_pair(st)
        near_held = held is not None and _jump(bid, ask, *held) <= threshold
        rejected: tuple[Decimal, Decimal] | None = None
        if not near_held:
            if held is not None:
                rejected = held  # moved on to a different suspicious level
            elif expired is not None and _jump(bid, ask, *expired) > threshold:
                rejected = expired  # an expired level that did not come back
            st.held_bid, st.held_ask = bid, ask
            st.confirmations = 0
            st.last_seen_ms = now_ms
        if not refresh:
            st.confirmations += 1
            st.last_seen_ms = now_ms

        rejected_mid = _mid(*rejected) if rejected else None
        if st.confirmations >= inst.spike_confirm_ticks:
            self._clear_hold(st)
            st.ref_bid, st.ref_ask = bid, ask
            # spike_confirm_ticks == 1: confirmed on the first tick, never held
            return SpikeDecision(SpikeVerdict.CONFIRMED, jump, ref_mid, rejected_level=rejected_mid,
                                 released=was_held)
        return SpikeDecision(SpikeVerdict.HOLD, jump, ref_mid, hold_started=not was_held,
                             rejected_level=rejected_mid)

    @staticmethod
    def _held_pair(st: _State) -> tuple[Decimal, Decimal] | None:
        if st.held_bid is None or st.held_ask is None:
            return None
        return (st.held_bid, st.held_ask)

    @staticmethod
    def _clear_hold(st: _State) -> None:
        st.held_bid = st.held_ask = None
        st.last_seen_ms = 0
        st.confirmations = 0
