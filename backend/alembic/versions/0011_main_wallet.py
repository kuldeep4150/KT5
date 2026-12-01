"""main wallet: one per user; deposits and withdrawals move through it

Revision ID: 0011
Revises: 0010
Create Date: 2026-12-01
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0011"
down_revision: str | None = "0010"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_OLD = ("CLIENT_BALANCE", "CLIENT_CREDIT", "HOUSE_CASH", "HOUSE_CREDIT_FACILITY", "HOUSE_TRADING_PNL",
        "HOUSE_COMMISSION", "HOUSE_SWAP", "HOUSE_NEGATIVE_BALANCE", "HOUSE_ADJUSTMENT", "FX_CONVERSION")
_NEW = (*_OLD[:2], "CLIENT_WALLET", *_OLD[2:])
_CK = "ck_ledger_accounts_ledgerpurpose"
_HOUSE = "uq_ledger_accounts_house_purpose_currency"


def _check(values: tuple[str, ...]) -> str:
    return "purpose IN (" + ", ".join(f"'{v}'" for v in values) + ")"


def upgrade() -> None:
    op.create_table(
        "wallets",
        sa.Column("number", sa.BigInteger(), sa.Identity(start=70000001), nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name=op.f("fk_wallets_user_id_users"),
                                ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("number", name=op.f("pk_wallets")),
        sa.UniqueConstraint("user_id", name=op.f("uq_wallets_user_id")),
    )
    op.add_column("ledger_accounts", sa.Column("wallet_number", sa.BigInteger()))
    op.create_foreign_key(op.f("fk_ledger_accounts_wallet_number_wallets"), "ledger_accounts", "wallets",
                          ["wallet_number"], ["number"], ondelete="RESTRICT")
    op.drop_constraint(op.f(_CK), "ledger_accounts", type_="check")
    op.create_check_constraint(op.f(_CK), "ledger_accounts", _check(_NEW))
    op.create_check_constraint(op.f("ck_ledger_accounts_wallet_linked"), "ledger_accounts",
                               "(purpose = 'CLIENT_WALLET') = (wallet_number IS NOT NULL)")
    op.create_index("uq_ledger_accounts_wallet", "ledger_accounts", ["wallet_number"], unique=True,
                    postgresql_where=sa.text("wallet_number IS NOT NULL"))
    # wallet ledgers have no trading account, like house ledgers: keep them out of "one per currency"
    op.drop_index(_HOUSE, table_name="ledger_accounts")
    op.create_index(_HOUSE, "ledger_accounts", ["purpose", "currency"], unique=True,
                    postgresql_where=sa.text("trading_account_login IS NULL AND wallet_number IS NULL"))
    op.alter_column("deposit_requests", "account_login", existing_type=sa.BigInteger(), nullable=True)
    op.alter_column("withdrawal_requests", "account_login", existing_type=sa.BigInteger(), nullable=True)
    # the last line of defence: whatever the application does, a wallet can never go below zero
    op.execute("""
CREATE OR REPLACE FUNCTION kt5_wallet_not_negative() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF EXISTS (SELECT 1 FROM ledger_accounts WHERE id = NEW.ledger_account_id AND purpose = 'CLIENT_WALLET')
       AND (SELECT sum(credit) - sum(debit) FROM journal_lines WHERE ledger_account_id = NEW.ledger_account_id) < 0
    THEN
        RAISE EXCEPTION 'KT5: a wallet balance cannot be negative';
    END IF;
    RETURN NULL;
END $$""")
    op.execute("""
CREATE CONSTRAINT TRIGGER trg_journal_lines_wallet
    AFTER INSERT ON journal_lines
    DEFERRABLE INITIALLY DEFERRED
    FOR EACH ROW EXECUTE FUNCTION kt5_wallet_not_negative()""")
    # every existing user gets a wallet now, with its ledger
    op.execute("INSERT INTO wallets (user_id) SELECT id FROM users ORDER BY created_at, id")
    op.execute("""
INSERT INTO ledger_accounts (code, name, kind, purpose, currency, wallet_number)
SELECT 'WALLET:' || number, 'Main wallet ' || number, 'LIABILITY', 'CLIENT_WALLET', 'USD', number FROM wallets""")


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS trg_journal_lines_wallet ON journal_lines")
    op.execute("DROP FUNCTION IF EXISTS kt5_wallet_not_negative()")
    # refuses (by foreign key) if wallets were ever used: money history is not thrown away
    op.execute("DELETE FROM ledger_accounts WHERE purpose = 'CLIENT_WALLET'")
    op.alter_column("deposit_requests", "account_login", existing_type=sa.BigInteger(), nullable=False)
    op.alter_column("withdrawal_requests", "account_login", existing_type=sa.BigInteger(), nullable=False)
    op.drop_index(_HOUSE, table_name="ledger_accounts")
    op.create_index(_HOUSE, "ledger_accounts", ["purpose", "currency"], unique=True,
                    postgresql_where=sa.text("trading_account_login IS NULL"))
    op.drop_index("uq_ledger_accounts_wallet", table_name="ledger_accounts")
    op.drop_constraint(op.f("ck_ledger_accounts_wallet_linked"), "ledger_accounts", type_="check")
    op.drop_constraint(op.f(_CK), "ledger_accounts", type_="check")
    op.create_check_constraint(op.f(_CK), "ledger_accounts", _check(_OLD))
    op.drop_constraint(op.f("fk_ledger_accounts_wallet_number_wallets"), "ledger_accounts", type_="foreignkey")
    op.drop_column("ledger_accounts", "wallet_number")
    op.drop_table("wallets")
