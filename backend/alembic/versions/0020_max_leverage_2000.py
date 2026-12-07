"""maximum leverage 2000 for every account group

Revision ID: 0020
Revises: 0019
"""
from alembic import op

revision = "0020"
down_revision = "0019"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("UPDATE account_groups SET max_leverage = 2000")


def downgrade() -> None:
    op.execute("UPDATE account_groups SET max_leverage = 500")
