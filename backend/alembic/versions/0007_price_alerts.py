"""price alerts

Revision ID: 0007
Revises: 0006
Create Date: 2026-11-30
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0007"
down_revision: str | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _enum(name: str, *values: str) -> sa.Enum:
    return sa.Enum(*values, name=name, native_enum=False, create_constraint=True, length=32)


def upgrade() -> None:
    op.create_table(
        "price_alerts",
        sa.Column("id", sa.BigInteger(), sa.Identity(), nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("instrument_id", sa.Integer(), nullable=False),
        sa.Column("group_id", sa.Integer(), nullable=False),
        sa.Column("direction", _enum("alertdirection", "ABOVE", "BELOW"), nullable=False),
        sa.Column("price", sa.Numeric(18, 8), nullable=False),
        sa.Column("note", sa.String(120)),
        sa.Column("status", _enum("alertstatus", "ACTIVE", "TRIGGERED"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("triggered_at", sa.DateTime(timezone=True)),
        sa.Column("triggered_price", sa.Numeric(18, 8)),
        sa.CheckConstraint("price > 0", name=op.f("ck_price_alerts_positive_price")),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name=op.f("fk_price_alerts_user_id_users"),
                                ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["instrument_id"], ["instruments.id"],
                                name=op.f("fk_price_alerts_instrument_id_instruments"), ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["group_id"], ["account_groups.id"],
                                name=op.f("fk_price_alerts_group_id_account_groups"), ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_price_alerts")),
    )
    op.create_index("ix_price_alerts_user_created", "price_alerts", ["user_id", "created_at"])
    op.create_index("ix_price_alerts_active", "price_alerts", ["instrument_id"],
                    postgresql_where=sa.text("status = 'ACTIVE'"))


def downgrade() -> None:
    op.drop_table("price_alerts")
