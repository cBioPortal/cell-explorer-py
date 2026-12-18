"""add dataset metadata strata

Revision ID: c7e1a93b5d20
Revises: b4d8f2a6c9e1
Create Date: 2026-12-09 12:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'c7e1a93b5d20'
down_revision: Union[str, Sequence[str], None] = 'b4d8f2a6c9e1'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column("dataset_metadata", sa.Column("strata", sa.JSON(), nullable=True))


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column("dataset_metadata", "strata")
