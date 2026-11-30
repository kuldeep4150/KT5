"""USDT withdrawal requests, per-account commission, swap on every night

Revision ID: 0009
Revises: 0008
Create Date: 2026-11-30
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0009"
down_revision: str | None = "0008"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None
_SWAP = "ck_instruments_triple_swap_day"


def _enum(name: str, *values: str) -> sa.Enum:
    return sa.Enum(*values, name=name, native_enum=False, create_constraint=True, length=32)


def upgrade() -> None:
    op.add_column("trading_accounts", sa.Column("commission_per_lot", sa.Numeric(18, 2)))
    op.create_check_constraint(op.f("ck_trading_accounts_account_commission_nonneg"), "trading_accounts",
                               "commission_per_lot >= 0")
    op.drop_constraint(op.f(_SWAP), "instruments", type_="check")
    op.create_check_constraint(op.f(_SWAP), "instruments", "triple_swap_day BETWEEN 0 AND 7")
    op.create_table(
        "withdrawal_requests",
        sa.Column("id", sa.BigInteger(), sa.Identity(), nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("account_login", sa.BigInteger(), nullable=False),
        sa.Column("request_id", sa.String(64), nullable=False),
        sa.Column("network", _enum("cryptonetwork", "TRC20", "BEP20"), nullable=False),
        sa.Column("address", sa.String(64), nullable=False),
        sa.Column("amount", sa.Numeric(18, 2), nullable=False),
        sa.Column("status", _enum("withdrawalstatus", "PENDING", "PAID", "REJECTED"), nullable=False),
        sa.Column("tx_hash", sa.String(80)),
        sa.Column("comment", sa.String(180)),
        sa.Column("entry_id", sa.BigInteger()),
        sa.Column("refund_entry_id", sa.BigInteger()),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("decided_at", sa.DateTime(timezone=True)),
        sa.Column("decided_by", postgresql.UUID(as_uuid=True)),
        sa.CheckConstraint("amount > 0", name=op.f("ck_withdrawal_requests_positive_amount")),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name=op.f("fk_withdrawal_requests_user_id_users"),
                                ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["account_login"], ["trading_accounts.login"],
                                name=op.f("fk_withdrawal_requests_account_login_trading_accounts"),
                                ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["entry_id"], ["journal_entries.id"],
                                name=op.f("fk_withdrawal_requests_entry_id_journal_entries")),
        sa.ForeignKeyConstraint(["refund_entry_id"], ["journal_entries.id"],
                                name=op.f("fk_withdrawal_requests_refund_entry_id_journal_entries")),
        sa.ForeignKeyConstraint(["decided_by"], ["users.id"],
                                name=op.f("fk_withdrawal_requests_decided_by_users")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_withdrawal_requests")),
    )
    op.create_index("uq_withdrawal_requests_request", "withdrawal_requests", ["user_id", "request_id"], unique=True)
    op.create_index("uq_withdrawal_requests_tx", "withdrawal_requests", ["network", "tx_hash"], unique=True,
                    postgresql_where=sa.text("tx_hash IS NOT NULL"))
    op.create_index("ix_withdrawal_requests_user", "withdrawal_requests", ["user_id", "id"])
    op.create_index("ix_withdrawal_requests_status", "withdrawal_requests", ["status", "id"])


def downgrade() -> None:
    op.drop_table("withdrawal_requests")
    op.execute("UPDATE instruments SET triple_swap_day = 3 WHERE triple_swap_day = 0")
    op.drop_constraint(op.f(_SWAP), "instruments", type_="check")
    op.create_check_constraint(op.f(_SWAP), "instruments", "triple_swap_day BETWEEN 1 AND 7")
    op.drop_constraint(op.f("ck_trading_accounts_account_commission_nonneg"), "trading_accounts", type_="check")
    op.drop_column("trading_accounts", "commission_per_lot")
