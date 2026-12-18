"""store descriptors

Revision ID: c5e9a1b7d3f6
Revises: a9d3e5f7c2b4
Create Date: 2026-12-13 15:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'c5e9a1b7d3f6'
down_revision: Union[str, Sequence[str], None] = 'a9d3e5f7c2b4'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# Frozen copy of services/descriptors.GENE_SYMBOL_COLUMNS at the time of this
# migration. Migrations must not import app code.
GENE_SYMBOL_COLUMNS = (
    "feature_name", "gene_symbol", "GeneSymbol", "gene_symbols", "var_name",
    "gene_name", "gene_short_name", "symbol", "name", "gene",
)

metadata_table = sa.table(
    "dataset_store_metadata",
    sa.column("store_id", sa.Uuid()),
    sa.column("var_columns", sa.JSON()),
    sa.column("fetched_at", sa.DateTime()),
    sa.column("descriptors", sa.JSON()),
)


def upgrade() -> None:
    """Upgrade schema.

    Rows harvested before this revision get only gene_symbol_column, derived
    from the stored var_columns; the other descriptors fill in on the next
    harvest. Rows never harvested stay NULL.
    """
    op.add_column("dataset_store_metadata", sa.Column("descriptors", sa.JSON(), nullable=True))
    conn = op.get_bind()
    rows = conn.execute(
        sa.select(metadata_table.c.store_id, metadata_table.c.var_columns).where(
            metadata_table.c.fetched_at.is_not(None)
        )
    ).all()
    for store_id, var_columns in rows:
        present = set(var_columns or [])
        column = next((c for c in GENE_SYMBOL_COLUMNS if c in present), None)
        conn.execute(
            sa.update(metadata_table)
            .where(metadata_table.c.store_id == store_id)
            .values(descriptors={"gene_symbol_column": column})
        )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column("dataset_store_metadata", "descriptors")
