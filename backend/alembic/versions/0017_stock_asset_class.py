"""allow asset class STOCK (for the Nifty 100 shares)

Revision ID: 0017
Revises: 0016
Create Date: 2026-12-02
"""
from collections.abc import Sequence

from alembic import op

revision: str = "0017"
down_revision: str | None = "0016"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_DROP = """
DO $$
DECLARE c text;
BEGIN
  FOR c IN SELECT conname FROM pg_constraint
           WHERE conrelid = 'instruments'::regclass AND contype = 'c'
             AND pg_get_constraintdef(oid) LIKE '%asset_class%'
  LOOP
    EXECUTE format('ALTER TABLE instruments DROP CONSTRAINT %I', c);
  END LOOP;
END $$;
"""


def upgrade() -> None:
    op.execute(_DROP)
    op.execute("ALTER TABLE instruments ADD CONSTRAINT ck_instruments_assetclass CHECK "
               "(asset_class IN ('FOREX','METAL','INDEX','COMMODITY','CRYPTO','STOCK'))")


def downgrade() -> None:
    op.execute("DELETE FROM instruments WHERE asset_class = 'STOCK'")
    op.execute("ALTER TABLE instruments DROP CONSTRAINT IF EXISTS ck_instruments_assetclass")
    op.execute("ALTER TABLE instruments ADD CONSTRAINT ck_instruments_assetclass CHECK "
               "(asset_class IN ('FOREX','METAL','INDEX','COMMODITY','CRYPTO'))")
