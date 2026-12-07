"""client IDs (sign in with email or ID), admin-created IDs, and the minimum time before a client may close a trade

Revision ID: 0023
Revises: 0022
Create Date: 2026-12-07
"""
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "0023"
down_revision = "0022"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("CREATE SEQUENCE IF NOT EXISTS client_id_seq START 100001")
    # existing users are numbered by the default, oldest first
    op.add_column("users", sa.Column("client_id", sa.BigInteger(), nullable=True))
    op.execute("""
        UPDATE users u SET client_id = n.id FROM (
            SELECT id, nextval('client_id_seq') AS id FROM (SELECT id FROM users ORDER BY created_at, id) o
        ) n WHERE u.id = n.id
    """)
    op.alter_column("users", "client_id", nullable=False, server_default=sa.text("nextval('client_id_seq')"))
    op.create_unique_constraint("uq_users_client_id", "users", ["client_id"])
    op.add_column("users", sa.Column("created_by_admin_id", postgresql.UUID(as_uuid=True), nullable=True))
    op.add_column("users", sa.Column("activation_hash", sa.CHAR(64), nullable=True))
    op.add_column("users", sa.Column("activation_expires_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("users", sa.Column("activated_at", sa.DateTime(timezone=True), nullable=True))
    op.create_foreign_key("fk_users_created_by_admin", "users", "users", ["created_by_admin_id"], ["id"],
                          ondelete="SET NULL")
    op.add_column("account_groups", sa.Column("min_close_seconds", sa.Integer(), nullable=False,
                                              server_default=sa.text("300")))
    op.create_check_constraint("ck_account_groups_min_close_seconds", "account_groups",
                               "min_close_seconds BETWEEN 0 AND 86400")


def downgrade() -> None:
    op.drop_constraint("ck_account_groups_min_close_seconds", "account_groups", type_="check")
    op.drop_column("account_groups", "min_close_seconds")
    op.drop_constraint("fk_users_created_by_admin", "users", type_="foreignkey")
    for c in ("activated_at", "activation_expires_at", "activation_hash", "created_by_admin_id"):
        op.drop_column("users", c)
    op.drop_constraint("uq_users_client_id", "users", type_="unique")
    op.drop_column("users", "client_id")
    op.execute("DROP SEQUENCE IF EXISTS client_id_seq")
