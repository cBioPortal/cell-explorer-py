"""dataset_field_bindings.id_column: an optional, administrator-set column of ontology IDs

Revision ID: d4f0b6a8c2e5
Revises: c2e8a4f6d0b3
Create Date: 2026-12-16 18:30:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'd4f0b6a8c2e5'
down_revision: Union[str, Sequence[str], None] = 'c2e8a4f6d0b3'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("dataset_field_bindings") as batch:
        batch.add_column(sa.Column("id_column", sa.String(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("dataset_field_bindings") as batch:
        batch.drop_column("id_column")
