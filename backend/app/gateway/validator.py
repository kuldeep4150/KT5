"""Pure tick-validation logic (no IO), so it is fully unit-testable."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum

from app.gateway.protocol import TickItem
from app.gateway.registry import InstrumentInfo


class TickReject(StrEnum):
    UNKNOWN_SYMBOL = "UNKNOWN_SYMBOL"
    BAD_PRICE = "BAD_PRICE"
    CROSSED = "CROSSED"
    PRECISION = "PRECISION"
    TOO_OLD = "TOO_OLD"
    FUTURE_TS = "FUTURE_TS"
    DUPLICATE_SEQ = "DUPLICATE_SEQ"


@dataclass(frozen=True, slots=True)
class ValidationConfig:
    max_age_ms: int = 5000
    max_future_ms: int = 1000


def _decimals(d: Decimal) -> int:
    exp = d.normalize().as_tuple().exponent
    return -exp if isinstance(exp, int) and exp < 0 else 0


def validate_tick(
    item: TickItem, inst: InstrumentInfo, now_ms: int, cfg: ValidationConfig
) -> TickReject | None:
    if item.bid <= 0 or item.ask <= 0:
        return TickReject.BAD_PRICE
    if item.ask < item.bid:
        return TickReject.CROSSED
    if _decimals(item.bid) > inst.digits or _decimals(item.ask) > inst.digits:
        return TickReject.PRECISION
    if item.ts - now_ms > cfg.max_future_ms:
        return TickReject.FUTURE_TS
    # refresh items re-send an unchanged quote with its original timestamp
    if not item.refresh and now_ms - item.ts > cfg.max_age_ms:
        return TickReject.TOO_OLD
    return None


@dataclass(slots=True)
class SeqResult:
    accepted: bool
    gap: int = 0  # number of missing sequence numbers before this one


class SequenceGuard:
    """Per-connection strictly-increasing sequence check."""

    __slots__ = ("last",)

    def __init__(self) -> None:
        self.last: int | None = None

    def observe(self, seq: int) -> SeqResult:
        if self.last is not None and seq <= self.last:
            return SeqResult(accepted=False)
        gap = 0 if self.last is None else seq - self.last - 1
        self.last = seq
        return SeqResult(accepted=True, gap=gap)
