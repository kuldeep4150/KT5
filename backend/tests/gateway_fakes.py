"""In-memory doubles for gateway tests (no Redis / Postgres)."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from app.gateway.auth import hash_api_key, verify_api_key
from app.gateway.registry import InstrumentInfo
from app.gateway.sinks import AuthenticatedSource
from app.market.quote import Quote, QuoteStatus
from app.models.enums import BridgeEventType

GOOD_KEY = "kt5b_test_key_0123456789abcdef"


def instrument(id_: int, symbol: str, digits: int, source: str | None = None, stale_ms: int = 3000,
               jump_pct: str = "1", confirm: int = 3,
               contract: str = "100000") -> InstrumentInfo:
    point = Decimal(1).scaleb(-digits)
    return InstrumentInfo(id=id_, symbol=symbol, source_symbol=source or symbol, digits=digits,
                          point=point, tick_size=point, contract_size=Decimal(contract),
                          volume_min=Decimal("0.01"), volume_max=Decimal("100"),
                          volume_step=Decimal("0.01"), stale_after_ms=stale_ms,
                          max_tick_jump_pct=Decimal(jump_pct), spike_confirm_ticks=confirm)


class FakeClock:
    def __init__(self, now_ms: int = 1_764_300_000_000) -> None:
        self.now = now_ms

    def __call__(self) -> int:
        return self.now


class MemorySink:
    def __init__(self) -> None:
        self.quotes: list[Quote] = []
        self.statuses: list[tuple[str, QuoteStatus]] = []
        self.touches: list[str] = []
        # every status write to the quote hash, in order (publish writes OK)
        self.status_log: list[tuple[str, QuoteStatus]] = []

    async def publish(self, quotes: list[Quote]) -> None:
        self.quotes.extend(quotes)
        self.status_log.extend((q.symbol, QuoteStatus.OK) for q in quotes)

    async def touch(self, symbols: list[str], received_ms: int) -> None:
        self.touches.extend(symbols)

    async def set_status(self, symbol: str, status: QuoteStatus, at_ms: int) -> None:
        self.statuses.append((symbol, status))
        self.status_log.append((symbol, status))


class MemoryTicks:
    def __init__(self) -> None:
        self.rows: list[tuple[int, Quote]] = []

    def enqueue(self, source_id: int, quotes: list[Quote]) -> None:
        self.rows.extend((source_id, q) for q in quotes)


class MemoryHealth:
    def __init__(self) -> None:
        self.sources = {"mt5-feed-1": (1, hash_api_key(GOOD_KEY))}
        self.events: list[tuple[int, BridgeEventType, int | None, dict[str, Any] | None]] = []
        self.connects: list[int] = []
        self.disconnects: list[tuple[int, str]] = []
        self.activities: list[tuple[int, int | None]] = []

    async def authenticate(self, name: str, key: str, peer_ip: str | None) -> AuthenticatedSource | None:
        found = self.sources.get(name)
        if found is None or not verify_api_key(key, found[1]):
            return None
        return AuthenticatedSource(id=found[0], name=name)

    def connected(self, source_id: int, at_ms: int, terminal: dict[str, Any]) -> None:
        self.connects.append(source_id)

    def disconnected(self, source_id: int, at_ms: int, reason: str) -> None:
        self.disconnects.append((source_id, reason))

    def activity(self, source_id: int, last_seq: int | None, last_tick_ms: int | None,
                 last_hb_ms: int | None) -> None:
        self.activities.append((source_id, last_seq))

    def event(self, source_id: int, event_type: BridgeEventType, instrument_id: int | None = None,
              details: dict[str, Any] | None = None) -> None:
        self.events.append((source_id, event_type, instrument_id, details))

    def event_types(self) -> list[BridgeEventType]:
        return [e[1] for e in self.events]
