"""each client belongs to a sub-broker (an ADMIN); empty = the company's own client

Revision ID: 0024
Revises: 0023
Create Date: 2026-12-07
"""
from alembic import op

revision = "0024"
down_revision = "0023"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS owner_admin_id UUID")
    op.create_foreign_key("fk_users_owner_admin", "users", "users", ["owner_admin_id"], ["id"], ondelete="SET NULL")
    op.create_index("ix_users_owner_admin_id", "users", ["owner_admin_id"])
    # clients an admin already created keep belonging to that admin
    op.execute("UPDATE users SET owner_admin_id = created_by_admin_id "
               "WHERE created_by_admin_id IS NOT NULL AND owner_admin_id IS NULL "
               "AND EXISTS (SELECT 1 FROM users a WHERE a.id = users.created_by_admin_id AND a.role = 'ADMIN')")


def downgrade() -> None:
    op.drop_index("ix_users_owner_admin_id", table_name="users")
    op.drop_constraint("fk_users_owner_admin", "users", type_="foreignkey")
    op.drop_column("users", "owner_admin_id")
