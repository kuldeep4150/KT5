"""Commission and swap are zero everywhere

Revision ID: 0019
Revises: 0018
Create Date: 2026-12-02

The house charges no commission and no swap. This sets every group's commission and every
symbol's swap to zero (swap mode DISABLED), and clears any per-symbol or per-account figures
that would still charge something. Staff can raise them again in the Back office whenever
they want; this only changes today's values.
"""
from collections.abc import Sequence

from alembic import op

revision: str = "0019"
down_revision: str | None = "0018"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("UPDATE account_groups SET commission_per_lot = 0")
    op.execute("UPDATE instruments SET swap_mode = 'DISABLED', swap_long = 0, swap_short = 0")
    op.execute("UPDATE group_symbols SET commission_per_lot = 0 WHERE commission_per_lot IS NOT NULL")
    op.execute("UPDATE group_symbols SET swap_long = 0 WHERE swap_long IS NOT NULL")
    op.execute("UPDATE group_symbols SET swap_short = 0 WHERE swap_short IS NOT NULL")
    op.execute("UPDATE trading_accounts SET commission_per_lot = 0 WHERE commission_per_lot IS NOT NULL")


def downgrade() -> None:
    pass  # the earlier values are not kept; set them again in the Back office if needed
