"""add fields table; filters point at fields

Revision ID: b8e2f4a6c1d3
Revises: c5e9a1b7d3f6
Create Date: 2026-12-14 10:00:00.000000

"""
from datetime import datetime, timezone
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'b8e2f4a6c1d3'
down_revision: Union[str, Sequence[str], None] = 'c5e9a1b7d3f6'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# (key, label, canonical). Frozen here on purpose; tests compare it to SCHEMA_FIELDS.
SEED_FIELDS = (
    ("tissue", "Tissue", "tissue"),
    ("cell_type", "Cell type", "cell_type"),
    ("disease", "Disease", "disease"),
    ("assay", "Assay", "assay"),
    ("organism", "Organism", "organism"),
    ("cancer_type", "Cancer type", "cancer_type"),
    ("sex", "Sex", "sex"),
    ("development_stage", "Development stage", "development_stage"),
    ("is_primary", "Is primary data", "is_primary_data"),
)

fields_t = sa.table(
    "fields",
    sa.column("key", sa.String), sa.column("label", sa.String), sa.column("kind", sa.String),
    sa.column("canonical", sa.String), sa.column("suggested", sa.JSON),
    sa.column("description", sa.String),
    sa.column("created_at", sa.DateTime), sa.column("updated_at", sa.DateTime),
)
filters_t = sa.table(
    "filters",
    sa.column("key", sa.String), sa.column("label", sa.String),
    sa.column("canonical", sa.String), sa.column("suggested", sa.JSON),
)


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "fields",
        sa.Column("key", sa.String(), nullable=False),
        sa.Column("label", sa.String(), nullable=False),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("canonical", sa.String(), nullable=False),
        sa.Column("suggested", sa.JSON(), nullable=False, server_default="[]"),
        sa.Column("description", sa.String(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("key"),
    )
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    op.bulk_insert(
        fields_t,
        [
            {"key": key, "label": label, "kind": "schema", "canonical": canonical,
             "suggested": [], "description": None, "created_at": now, "updated_at": now}
            for key, label, canonical in SEED_FIELDS
        ],
    )

    conn = op.get_bind()
    schema_keys = {key for key, _, _ in SEED_FIELDS}
    for row in conn.execute(sa.select(filters_t.c.key, filters_t.c.label,
                                      filters_t.c.canonical, filters_t.c.suggested)):
        values = {"label": row.label, "canonical": row.canonical, "suggested": row.suggested}
        if row.key in schema_keys:
            conn.execute(fields_t.update().where(fields_t.c.key == row.key).values(**values))
        else:
            conn.execute(fields_t.insert().values(
                key=row.key, kind="custom", description=None,
                created_at=now, updated_at=now, **values,
            ))

    # Expand only: the old pod still reads label / canonical / suggested during a
    # rolling deploy, so they stay one release (nullable, as the new model leaves
    # them out); a later contract migration drops them.
    with op.batch_alter_table("filters") as batch_op:
        batch_op.alter_column("label", existing_type=sa.String(), nullable=True)
        batch_op.alter_column("canonical", existing_type=sa.String(), nullable=True)
        batch_op.alter_column("suggested", existing_type=sa.JSON(), nullable=True,
                              existing_server_default="[]")
        batch_op.create_foreign_key("fk_filters_key_fields", "fields", ["key"], ["key"])


def downgrade() -> None:
    """Downgrade schema.

    Writes each field's current label / canonical / suggested back to its filter,
    so edits made after the upgrade (and filters added since) survive.
    """
    with op.batch_alter_table("filters") as batch_op:
        batch_op.drop_constraint("fk_filters_key_fields", type_="foreignkey")

    conn = op.get_bind()
    for row in conn.execute(sa.select(fields_t.c.key, fields_t.c.label,
                                      fields_t.c.canonical, fields_t.c.suggested)).all():
        conn.execute(filters_t.update().where(filters_t.c.key == row.key).values(
            label=row.label, canonical=row.canonical, suggested=row.suggested,
        ))

    with op.batch_alter_table("filters") as batch_op:
        batch_op.alter_column("label", existing_type=sa.String(), nullable=False)
        batch_op.alter_column("canonical", existing_type=sa.String(), nullable=False)
        batch_op.alter_column("suggested", existing_type=sa.JSON(), nullable=False,
                              existing_server_default="[]")

    op.drop_table("fields")
