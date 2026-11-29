"""risk engine: credit forfeiture on stop-out, idempotent swap charges

Revision ID: 0004
Revises: 0003
Create Date: 2026-11-29
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("account_groups", sa.Column("forfeit_credit_on_stop_out", sa.Boolean(),
                                              server_default=sa.text("true"), nullable=False))
    op.create_table(
        "swap_charges",
        sa.Column("position_ticket", sa.BigInteger(), nullable=False),
        sa.Column("rollover_date", sa.Date(), nullable=False),
        sa.Column("days", sa.Integer(), nullable=False),
        sa.Column("amount", sa.Numeric(18, 2), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("days BETWEEN 1 AND 7", name=op.f("ck_swap_charges_days_range")),
        sa.ForeignKeyConstraint(["position_ticket"], ["positions.ticket"], ondelete="RESTRICT",
                                name=op.f("fk_swap_charges_position_ticket_positions")),
        sa.PrimaryKeyConstraint("position_ticket", "rollover_date", name=op.f("pk_swap_charges")),
    )


def downgrade() -> None:
    op.drop_table("swap_charges")
    op.drop_column("account_groups", "forfeit_credit_on_stop_out")
