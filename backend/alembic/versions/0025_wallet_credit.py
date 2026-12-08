"""wallet credit: a second ledger per wallet for bonus credit (tradable, never withdrawable)

Revision ID: 0025
Revises: 0024
Create Date: 2026-12-08
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0025"
down_revision: str | None = "0024"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_OLD = ("CLIENT_BALANCE", "CLIENT_CREDIT", "CLIENT_WALLET", "HOUSE_CASH", "HOUSE_CREDIT_FACILITY",
        "HOUSE_TRADING_PNL", "HOUSE_COMMISSION", "HOUSE_SWAP", "HOUSE_NEGATIVE_BALANCE", "HOUSE_ADJUSTMENT",
        "FX_CONVERSION")
_NEW = (*_OLD[:3], "WALLET_CREDIT", *_OLD[3:])
_CK = "ck_ledger_accounts_ledgerpurpose"
_LINKED = "ck_ledger_accounts_wallet_linked"


def _check(values: tuple[str, ...]) -> str:
    return "purpose IN (" + ", ".join(f"'{v}'" for v in values) + ")"


def upgrade() -> None:
    op.drop_constraint(op.f(_CK), "ledger_accounts", type_="check")
    op.create_check_constraint(op.f(_CK), "ledger_accounts", _check(_NEW))
    op.drop_constraint(op.f(_LINKED), "ledger_accounts", type_="check")
    op.create_check_constraint(op.f(_LINKED), "ledger_accounts",
                               "(purpose IN ('CLIENT_WALLET','WALLET_CREDIT')) = (wallet_number IS NOT NULL)")
    # one ledger per wallet and purpose (the money one and the credit one)
    op.drop_index("uq_ledger_accounts_wallet", table_name="ledger_accounts")
    op.create_index("uq_ledger_accounts_wallet", "ledger_accounts", ["wallet_number", "purpose"], unique=True,
                    postgresql_where=sa.text("wallet_number IS NOT NULL"))
    op.execute("""
INSERT INTO ledger_accounts (code, name, kind, purpose, currency, wallet_number)
SELECT 'WALLETCREDIT:' || number, 'Wallet credit ' || number, 'LIABILITY', 'WALLET_CREDIT', 'USD', number
FROM wallets""")


def downgrade() -> None:
    # refuses (by foreign key) if wallet credit was ever used: money history is not thrown away
    op.execute("DELETE FROM ledger_accounts WHERE purpose = 'WALLET_CREDIT'")
    op.drop_index("uq_ledger_accounts_wallet", table_name="ledger_accounts")
    op.create_index("uq_ledger_accounts_wallet", "ledger_accounts", ["wallet_number"], unique=True,
                    postgresql_where=sa.text("wallet_number IS NOT NULL"))
    op.drop_constraint(op.f(_LINKED), "ledger_accounts", type_="check")
    op.create_check_constraint(op.f(_LINKED), "ledger_accounts", "(purpose = 'CLIENT_WALLET') = (wallet_number IS NOT NULL)")
    op.drop_constraint(op.f(_CK), "ledger_accounts", type_="check")
    op.create_check_constraint(op.f(_CK), "ledger_accounts", _check(_OLD))
