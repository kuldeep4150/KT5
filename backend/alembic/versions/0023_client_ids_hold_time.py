"""client IDs (sign in with email or ID), admin-created IDs, and the minimum time before a client may close a trade

Revision ID: 0023
Revises: 0022
Create Date: 2026-12-07
"""
import sqlalchemy as sa

from alembic import op

revision = "0023"
down_revision = "0022"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("CREATE SEQUENCE IF NOT EXISTS client_id_seq START 100001")
    op.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS client_id BIGINT")
    # existing users are numbered from 100001, oldest first
    op.execute("""
        UPDATE users SET client_id = numbered.num
        FROM (SELECT id AS uid, 100000 + row_number() OVER (ORDER BY created_at, id) AS num FROM users) AS numbered
        WHERE users.id = numbered.uid AND users.client_id IS NULL
    """)
    op.execute("SELECT setval('client_id_seq', COALESCE((SELECT max(client_id) FROM users), 100000))")
    op.alter_column("users", "client_id", nullable=False, server_default=sa.text("nextval('client_id_seq')"))
    op.create_unique_constraint("uq_users_client_id", "users", ["client_id"])
    op.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS created_by_admin_id UUID")
    op.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS activation_hash CHAR(64)")
    op.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS activation_expires_at TIMESTAMPTZ")
    op.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS activated_at TIMESTAMPTZ")
    op.create_foreign_key("fk_users_created_by_admin", "users", "users", ["created_by_admin_id"], ["id"],
                          ondelete="SET NULL")
    op.execute("ALTER TABLE account_groups ADD COLUMN IF NOT EXISTS min_close_seconds INTEGER NOT NULL DEFAULT 300")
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
