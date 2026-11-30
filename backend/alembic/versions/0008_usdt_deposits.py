"""USDT deposit wallets and requests

Revision ID: 0008
Revises: 0007
Create Date: 2026-11-30
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0008"
down_revision: str | None = "0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _enum(name: str, *values: str) -> sa.Enum:
    return sa.Enum(*values, name=name, native_enum=False, create_constraint=True, length=32)


def upgrade() -> None:
    op.create_table(
        "deposit_wallets",
        sa.Column("network", _enum("cryptonetwork", "TRC20", "BEP20"), nullable=False),
        sa.Column("address", sa.String(64), nullable=False),
        sa.Column("min_amount", sa.Numeric(18, 2), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column("updated_by", postgresql.UUID(as_uuid=True)),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("min_amount > 0", name=op.f("ck_deposit_wallets_positive_minimum")),
        sa.ForeignKeyConstraint(["updated_by"], ["users.id"], name=op.f("fk_deposit_wallets_updated_by_users")),
        sa.PrimaryKeyConstraint("network", name=op.f("pk_deposit_wallets")),
    )
    op.create_table(
        "deposit_requests",
        sa.Column("id", sa.BigInteger(), sa.Identity(), nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("account_login", sa.BigInteger(), nullable=False),
        sa.Column("network", _enum("cryptonetwork", "TRC20", "BEP20"), nullable=False),
        sa.Column("address", sa.String(64), nullable=False),
        sa.Column("tx_hash", sa.String(80), nullable=False),
        sa.Column("amount_claimed", sa.Numeric(18, 2), nullable=False),
        sa.Column("status", _enum("depositstatus", "PENDING", "APPROVED", "REJECTED"), nullable=False),
        sa.Column("amount_credited", sa.Numeric(18, 2)),
        sa.Column("comment", sa.String(180)),
        sa.Column("entry_id", sa.BigInteger()),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("decided_at", sa.DateTime(timezone=True)),
        sa.Column("decided_by", postgresql.UUID(as_uuid=True)),
        sa.CheckConstraint("amount_claimed > 0", name=op.f("ck_deposit_requests_positive_amount")),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name=op.f("fk_deposit_requests_user_id_users"),
                                ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["account_login"], ["trading_accounts.login"],
                                name=op.f("fk_deposit_requests_account_login_trading_accounts"), ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["entry_id"], ["journal_entries.id"],
                                name=op.f("fk_deposit_requests_entry_id_journal_entries")),
        sa.ForeignKeyConstraint(["decided_by"], ["users.id"], name=op.f("fk_deposit_requests_decided_by_users")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_deposit_requests")),
    )
    op.create_index("uq_deposit_requests_tx", "deposit_requests", ["network", "tx_hash"], unique=True,
                    postgresql_where=sa.text("status <> 'REJECTED'"))
    op.create_index("ix_deposit_requests_user", "deposit_requests", ["user_id", "id"])
    op.create_index("ix_deposit_requests_status", "deposit_requests", ["status", "id"])


def downgrade() -> None:
    op.drop_table("deposit_requests")
    op.drop_table("deposit_wallets")
