"""drop datasets.facet_columns; field bindings replace it

Revision ID: f2a4c6e8b0d1
Revises: d1f3a5c7e9b2
Create Date: 2026-12-14 18:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'f2a4c6e8b0d1'
down_revision: Union[str, Sequence[str], None] = 'd1f3a5c7e9b2'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

datasets_t = sa.table("datasets", sa.column("id", sa.Uuid()), sa.column("facet_columns", sa.JSON))
bindings_t = sa.table(
    "dataset_field_bindings",
    sa.column("dataset_id", sa.Uuid()), sa.column("field_key", sa.String),
    sa.column("source_column", sa.String), sa.column("constant", sa.String),
)


def upgrade() -> None:
    """Upgrade schema."""
    # The previous migration copied every entry into dataset_field_bindings.
    with op.batch_alter_table("datasets") as batch_op:
        batch_op.drop_column("facet_columns")


def downgrade() -> None:
    """Downgrade schema.

    Rebuild each dataset's mapping from its bindings: a column binding -> the
    column name, a none binding -> null. A constant has no facet_columns form and
    is left out; auto is an absent key, as before. The bindings are kept.
    """
    op.add_column(
        "datasets",
        sa.Column("facet_columns", sa.JSON(), nullable=False, server_default="{}"),
    )
    conn = op.get_bind()
    mappings: dict = {}
    rows = conn.execute(sa.select(
        bindings_t.c.dataset_id, bindings_t.c.field_key, bindings_t.c.source_column,
    ).where(bindings_t.c.constant.is_(None)))
    for dataset_id, key, column in rows:
        mappings.setdefault(dataset_id, {})[key] = column
    for dataset_id, mapping in mappings.items():
        conn.execute(
            datasets_t.update().where(datasets_t.c.id == dataset_id).values(facet_columns=mapping)
        )
