"""add dataset primary_status and the lineage table

Revision ID: b9d2f6a8c4e1
Revises: a7c3e5b9d1f4
Create Date: 2026-12-15 12:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'b9d2f6a8c4e1'
down_revision: Union[str, Sequence[str], None] = 'a7c3e5b9d1f4'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column("datasets", sa.Column(
        "primary_status", sa.String(), nullable=False, server_default="primary"))
    op.create_table(
        "dataset_lineage",
        sa.Column("dataset_id", sa.Uuid(), nullable=False),
        sa.Column("derived_from_dataset_id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(["dataset_id"], ["datasets.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["derived_from_dataset_id"], ["datasets.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("dataset_id", "derived_from_dataset_id"),
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_table("dataset_lineage")
    with op.batch_alter_table("datasets") as batch:
        batch.drop_column("primary_status")
