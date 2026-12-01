"""support chat: the client can clear it from their own view

Revision ID: 0015
Revises: 0014
Create Date: 2026-12-01
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0015"
down_revision: str | None = "0014"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("support_threads", sa.Column("cleared_id", sa.BigInteger(), server_default=sa.text("0"),
                                               nullable=False))


def downgrade() -> None:
    op.drop_column("support_threads", "cleared_id")
