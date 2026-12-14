"""add dataset field bindings; copy facet_columns into them

Revision ID: d1f3a5c7e9b2
Revises: b8e2f4a6c1d3
Create Date: 2026-12-14 12:00:00.000000

"""
import uuid
from datetime import datetime, timezone
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'd1f3a5c7e9b2'
down_revision: Union[str, Sequence[str], None] = 'b8e2f4a6c1d3'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

fields_t = sa.table(
    "fields",
    sa.column("key", sa.String), sa.column("label", sa.String), sa.column("kind", sa.String),
    sa.column("canonical", sa.String), sa.column("suggested", sa.JSON),
    sa.column("description", sa.String),
    sa.column("created_at", sa.DateTime), sa.column("updated_at", sa.DateTime),
)
datasets_t = sa.table("datasets", sa.column("id", sa.Uuid()), sa.column("facet_columns", sa.JSON))


def upgrade() -> None:
    """Upgrade schema."""
    bindings = op.create_table(
        "dataset_field_bindings",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("dataset_id", sa.Uuid(), nullable=False),
        sa.Column("field_key", sa.String(), nullable=False),
        sa.Column("source_column", sa.String(), nullable=True),
        sa.Column("constant", sa.String(), nullable=True),
        sa.CheckConstraint(
            "source_column IS NULL OR constant IS NULL",
            name="ck_dataset_field_bindings_one_source",
        ),
        sa.ForeignKeyConstraint(["dataset_id"], ["datasets.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["field_key"], ["fields.key"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "dataset_id", "field_key", name="uq_dataset_field_bindings_dataset_field"
        ),
    )

    # Every facet_columns entry becomes a row: a column name -> column binding,
    # null -> none. Every filter already has a field (previous migration); a key
    # that is no longer a filter gets a custom field named after it.
    conn = op.get_bind()
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    known = {row.key for row in conn.execute(sa.select(fields_t.c.key))}
    rows = []
    for dataset in conn.execute(sa.select(datasets_t.c.id, datasets_t.c.facet_columns)).all():
        for key, column in (dataset.facet_columns or {}).items():
            if key not in known:
                conn.execute(fields_t.insert().values(
                    key=key, label=key.replace("_", " ").title(), kind="custom",
                    canonical=key, suggested=[], description=None,
                    created_at=now, updated_at=now,
                ))
                known.add(key)
            rows.append({"id": uuid.uuid4(), "dataset_id": dataset.id, "field_key": key,
                         "source_column": column, "constant": None})
    if rows:
        op.bulk_insert(bindings, rows)


def downgrade() -> None:
    """Downgrade schema.

    facet_columns is still in place (this migration only reads it), so dropping
    the bindings restores the previous state. Custom fields made for stale keys stay.
    """
    op.drop_table("dataset_field_bindings")
