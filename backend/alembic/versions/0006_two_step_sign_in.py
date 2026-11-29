"""two-step sign-in: enabled time, last used step, recovery codes, failure lock

Revision ID: 0006
Revises: 0005
Create Date: 2026-11-29
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0006"
down_revision: str | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("users", sa.Column("mfa_enabled_at", sa.DateTime(timezone=True)))
    op.add_column("users", sa.Column("mfa_last_counter", sa.BigInteger()))
    op.add_column("users", sa.Column("mfa_recovery_hashes", postgresql.JSONB(none_as_null=True)))
    op.add_column("users", sa.Column("mfa_failures", sa.SmallInteger(), nullable=False, server_default="0"))
    op.add_column("users", sa.Column("mfa_locked_until", sa.DateTime(timezone=True)))


def downgrade() -> None:
    for column in ("mfa_locked_until", "mfa_failures", "mfa_recovery_hashes", "mfa_last_counter", "mfa_enabled_at"):
        op.drop_column("users", column)
