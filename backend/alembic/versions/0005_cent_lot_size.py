"""cent lot size: one lot on a cent account is 0.01 of a standard lot

Revision ID: 0005
Revises: 0004
Create Date: 2026-11-29
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Open positions and pending orders were sized and margined with the old lot: resizing it under them
# would change their value 100-fold. Refuse; close them first.
GUARD_SQL = """
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM positions p JOIN trading_accounts a ON a.login = p.account_login
                WHERE p.status = 'OPEN' AND a.currency = 'USC')
       OR EXISTS (SELECT 1 FROM orders o JOIN trading_accounts a ON a.login = o.account_login
                   WHERE o.state = 'PLACED' AND a.currency = 'USC') THEN
        RAISE EXCEPTION 'KT5: cent accounts hold open positions or pending orders: close them before changing the lot size';
    END IF;
END $$
"""


def upgrade() -> None:
    op.execute(GUARD_SQL)
    op.add_column("account_groups", sa.Column("lot_multiplier", sa.Numeric(10, 4),
                                              server_default=sa.text("1"), nullable=False))
    op.create_check_constraint(op.f("ck_account_groups_lot_multiplier"), "account_groups", "lot_multiplier > 0")
    op.execute("UPDATE account_groups SET lot_multiplier = 0.01 WHERE currency = 'USC'")


def downgrade() -> None:
    op.execute(GUARD_SQL)
    op.drop_constraint(op.f("ck_account_groups_lot_multiplier"), "account_groups", type_="check")
    op.drop_column("account_groups", "lot_multiplier")
