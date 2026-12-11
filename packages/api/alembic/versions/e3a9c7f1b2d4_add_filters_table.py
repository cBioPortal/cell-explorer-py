"""add filters table

Revision ID: e3a9c7f1b2d4
Revises: d5f2b8c4e1a7
Create Date: 2026-12-10 13:00:00.000000

"""
from datetime import datetime, timezone
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'e3a9c7f1b2d4'
down_revision: Union[str, Sequence[str], None] = 'd5f2b8c4e1a7'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# (key, label, order, canonical, suggested). Frozen here on purpose; tests import it.
SEED_FILTERS = (
    ("tissue", "Tissue", 10, "tissue", ["organ", "tissue_site"]),
    ("cell_type", "Cell type", 20, "cell_type", ["celltype", "author_cell_type"]),
    ("disease", "Disease", 30, "disease", ["condition"]),
    ("assay", "Assay", 40, "assay", []),
)


def upgrade() -> None:
    """Upgrade schema."""
    filters = op.create_table(
        "filters",
        sa.Column("key", sa.String(), nullable=False),
        sa.Column("label", sa.String(), nullable=False),
        sa.Column("order", sa.Integer(), nullable=False),
        sa.Column("canonical", sa.String(), nullable=False),
        sa.Column("suggested", sa.JSON(), nullable=False, server_default="[]"),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("key"),
    )
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    op.bulk_insert(
        filters,
        [
            {
                "key": key, "label": label, "order": order, "canonical": canonical,
                "suggested": suggested, "enabled": True,
                "created_at": now,
                "updated_at": now,
            }
            for key, label, order, canonical, suggested in SEED_FILTERS
        ],
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_table("filters")
