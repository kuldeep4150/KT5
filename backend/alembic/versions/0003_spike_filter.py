"""spike filter: per-instrument jump threshold / confirmations, SPIKE_* bridge events

Revision ID: 0003
Revises: 0002
Create Date: 2026-11-28
"""
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_OLD_EVENTS = ("CONNECT", "DISCONNECT", "HEARTBEAT_TIMEOUT", "SEQUENCE_GAP", "INVALID_TICK",
               "AUTH_FAILED", "SYMBOL_SPEC", "STALE", "RECOVERED")
_NEW_EVENTS = _OLD_EVENTS + ("SPIKE_HELD", "SPIKE_CONFIRMED", "SPIKE_REJECTED")
_CK = "ck_bridge_events_bridgeeventtype"


def _event_check(values: tuple[str, ...]) -> str:
    return "event_type IN (" + ", ".join(f"'{v}'" for v in values) + ")"


def upgrade() -> None:
    op.add_column("instruments", sa.Column("max_tick_jump_pct", sa.Numeric(10, 4),
                                           server_default=sa.text("1"), nullable=False))
    op.add_column("instruments", sa.Column("spike_confirm_ticks", sa.SmallInteger(),
                                           server_default=sa.text("3"), nullable=False))
    op.create_check_constraint(op.f("ck_instruments_spike_jump_pos"), "instruments", "max_tick_jump_pct > 0")
    op.create_check_constraint(op.f("ck_instruments_spike_confirm_range"), "instruments",
                               "spike_confirm_ticks BETWEEN 1 AND 20")
    # gold moves more per tick than FX majors
    op.execute("UPDATE instruments SET max_tick_jump_pct = 2 WHERE symbol = 'XAUUSD'")

    op.drop_constraint(op.f(_CK), "bridge_events", type_="check")
    op.create_check_constraint(op.f(_CK), "bridge_events", _event_check(_NEW_EVENTS))


def downgrade() -> None:
    new_only = ", ".join(f"'{v}'" for v in _NEW_EVENTS if v not in _OLD_EVENTS)
    op.execute(f"DELETE FROM bridge_events WHERE event_type IN ({new_only})")
    op.drop_constraint(op.f(_CK), "bridge_events", type_="check")
    op.create_check_constraint(op.f(_CK), "bridge_events", _event_check(_OLD_EVENTS))
    op.drop_constraint(op.f("ck_instruments_spike_confirm_range"), "instruments", type_="check")
    op.drop_constraint(op.f("ck_instruments_spike_jump_pos"), "instruments", type_="check")
    op.drop_column("instruments", "spike_confirm_ticks")
    op.drop_column("instruments", "max_tick_jump_pct")
