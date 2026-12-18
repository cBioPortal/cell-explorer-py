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
filters_t = sa.table("filters", sa.column("key", sa.String))
bindings_t = sa.table(
    "dataset_field_bindings",
    sa.column("dataset_id", sa.Uuid()), sa.column("field_key", sa.String),
    sa.column("source_column", sa.String), sa.column("constant", sa.String),
)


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

    # facet_columns itself stays one release (the old pod reads it during a rolling
    # deploy; the new model leaves it out); a later contract migration drops it.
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

    Rebuild every dataset's facet_columns from its bindings, so edits made after
    the upgrade survive: a column binding -> the column name, a none binding ->
    null. A constant has no facet_columns form and is left out; auto is an absent
    key. Only filter keys are written: the old app rejects any other key. Custom
    fields made for stale keys stay.
    """
    conn = op.get_bind()
    filter_keys = {row.key for row in conn.execute(sa.select(filters_t.c.key))}
    mappings: dict = {row.id: {} for row in conn.execute(sa.select(datasets_t.c.id))}
    rows = conn.execute(sa.select(
        bindings_t.c.dataset_id, bindings_t.c.field_key, bindings_t.c.source_column,
    ).where(bindings_t.c.constant.is_(None)))
    for dataset_id, key, column in rows:
        if key in filter_keys:
            mappings[dataset_id][key] = column
    for dataset_id, mapping in mappings.items():
        conn.execute(
            datasets_t.update().where(datasets_t.c.id == dataset_id).values(facet_columns=mapping)
        )
    op.drop_table("dataset_field_bindings")
