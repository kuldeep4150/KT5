"""Render `op.create_table(...)` code for the current models without a DB.

Used once to produce the body of alembic/versions/0001_initial_schema.py.
Later schema changes should use `alembic revision --autogenerate` against a
running Postgres instead.

    python scripts/render_initial_schema.py > /tmp/ops.py
"""

from alembic.autogenerate import render_python_code
from alembic.operations import ops
from alembic.runtime.migration import MigrationContext

from app.models import Base

ctx = MigrationContext.configure(
    dialect_name="postgresql",
    opts={"target_metadata": Base.metadata, "render_as_batch": False},
)

upgrade: list[ops.MigrateOperation] = []
for table in Base.metadata.sorted_tables:
    upgrade.append(ops.CreateTableOp.from_table(table))
    for index in sorted(table.indexes, key=lambda i: i.name or ""):
        upgrade.append(ops.CreateIndexOp.from_index(index))
for fkc in sorted(
    (fk for t in Base.metadata.sorted_tables for fk in t.foreign_key_constraints if fk.use_alter),
    key=lambda f: f.name or "",
):
    upgrade.append(ops.CreateForeignKeyOp.from_constraint(fkc))

print(render_python_code(ops.UpgradeOps(ops=upgrade), migration_context=ctx))
