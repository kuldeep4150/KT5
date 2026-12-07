"""referral codes: every user gets their own code, and we record who referred whom

Revision ID: 0022
Revises: 0021
Create Date: 2026-12-07
"""
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "0022"
down_revision = "0021"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("users", sa.Column("referral_code", sa.String(16), nullable=True))
    op.add_column("users", sa.Column("referred_by_id", postgresql.UUID(as_uuid=True), nullable=True))
    # a code for everyone who already exists (8 characters, upper case)
    op.execute("UPDATE users SET referral_code = "
               "upper(substr(md5(id::text || random()::text || clock_timestamp()::text), 1, 8))")
    op.alter_column("users", "referral_code", nullable=False)
    op.create_unique_constraint("uq_users_referral_code", "users", ["referral_code"])
    op.create_foreign_key("fk_users_referred_by", "users", "users", ["referred_by_id"], ["id"], ondelete="SET NULL")
    op.create_index("ix_users_referred_by_id", "users", ["referred_by_id"])


def downgrade() -> None:
    op.drop_index("ix_users_referred_by_id", table_name="users")
    op.drop_constraint("fk_users_referred_by", "users", type_="foreignkey")
    op.drop_constraint("uq_users_referral_code", "users", type_="unique")
    op.drop_column("users", "referred_by_id")
    op.drop_column("users", "referral_code")
