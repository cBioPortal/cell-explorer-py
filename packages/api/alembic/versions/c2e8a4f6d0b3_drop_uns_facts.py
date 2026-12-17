"""drop dataset_store_metadata.uns_facts (read but never used)

Revision ID: c2e8a4f6d0b3
Revises: a7c3e5f9b1d4
Create Date: 2026-12-16 18:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'c2e8a4f6d0b3'
down_revision: Union[str, Sequence[str], None] = 'a7c3e5f9b1d4'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("dataset_store_metadata") as batch:
        batch.drop_column("uns_facts")


def downgrade() -> None:
    with op.batch_alter_table("dataset_store_metadata") as batch:
        batch.add_column(sa.Column("uns_facts", sa.JSON(), nullable=False, server_default="{}"))
