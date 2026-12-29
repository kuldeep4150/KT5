"""allow asset class OPTION and trade mode LONG_ONLY (Nifty, Banknifty and Sensex options, buy only)

Revision ID: 0027
Revises: 0026
Create Date: 2026-12-29
"""
from collections.abc import Sequence

from alembic import op

revision: str = "0027"
down_revision: str | None = "0026"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _drop(column: str) -> str:
    return f"""
DO $$
DECLARE c text;
BEGIN
  FOR c IN SELECT conname FROM pg_constraint
           WHERE conrelid = 'instruments'::regclass AND contype = 'c'
             AND pg_get_constraintdef(oid) LIKE '%{column}%'
  LOOP
    EXECUTE format('ALTER TABLE instruments DROP CONSTRAINT %I', c);
  END LOOP;
END $$;
"""


def upgrade() -> None:
    op.execute(_drop("asset_class"))
    op.execute("ALTER TABLE instruments ADD CONSTRAINT ck_instruments_assetclass CHECK "
               "(asset_class IN ('FOREX','METAL','INDEX','COMMODITY','CRYPTO','STOCK','OPTION'))")
    op.execute(_drop("trade_mode"))
    op.execute("ALTER TABLE instruments ADD CONSTRAINT ck_instruments_symboltrademode CHECK "
               "(trade_mode IN ('FULL','LONG_ONLY','CLOSE_ONLY','DISABLED'))")


def downgrade() -> None:
    op.execute("DELETE FROM instrument_sessions WHERE instrument_id IN "
               "(SELECT id FROM instruments WHERE asset_class = 'OPTION')")
    op.execute("DELETE FROM instruments WHERE asset_class = 'OPTION'")
    op.execute("UPDATE instruments SET trade_mode = 'FULL' WHERE trade_mode = 'LONG_ONLY'")
    op.execute(_drop("asset_class"))
    op.execute("ALTER TABLE instruments ADD CONSTRAINT ck_instruments_assetclass CHECK "
               "(asset_class IN ('FOREX','METAL','INDEX','COMMODITY','CRYPTO','STOCK'))")
    op.execute(_drop("trade_mode"))
    op.execute("ALTER TABLE instruments ADD CONSTRAINT ck_instruments_symboltrademode CHECK "
               "(trade_mode IN ('FULL','CLOSE_ONLY','DISABLED'))")
