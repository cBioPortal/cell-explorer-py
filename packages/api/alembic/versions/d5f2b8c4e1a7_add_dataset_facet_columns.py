"""add dataset facet columns

Revision ID: d5f2b8c4e1a7
Revises: c7e1a93b5d20
Create Date: 2026-12-10 12:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'd5f2b8c4e1a7'
down_revision: Union[str, Sequence[str], None] = 'c7e1a93b5d20'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column(
        "datasets",
        sa.Column("facet_columns", sa.JSON(), nullable=False, server_default="{}"),
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column("datasets", "facet_columns")
