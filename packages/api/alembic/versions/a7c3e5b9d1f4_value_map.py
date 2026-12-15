"""add value map tables, store-metadata fact columns and the one-active-release index

Revision ID: a7c3e5b9d1f4
Revises: c5e7a9b1d3f2
Create Date: 2026-12-15 10:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'a7c3e5b9d1f4'
down_revision: Union[str, Sequence[str], None] = 'c5e7a9b1d3f2'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "dataset_value_map",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("dataset_id", sa.Uuid(), nullable=False),
        sa.Column("field_key", sa.String(), nullable=False),
        sa.Column("source_value", sa.String(), nullable=False),
        sa.Column("target", sa.String(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("suggestion_source", sa.String(), nullable=True),
        sa.Column("release_id", sa.Integer(), nullable=True),
        sa.Column("updated_by", sa.String(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["dataset_id"], ["datasets.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["release_id"], ["reference_releases.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("dataset_id", "field_key", "source_value", name="uq_value_map_entry"),
    )
    op.create_table(
        "dataset_value_map_history",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("batch_id", sa.Uuid(), nullable=False),
        sa.Column("dataset_id", sa.Uuid(), nullable=False),
        sa.Column("field_key", sa.String(), nullable=False),
        sa.Column("source_value", sa.String(), nullable=False),
        sa.Column("old_target", sa.String(), nullable=True),
        sa.Column("old_status", sa.String(), nullable=True),
        sa.Column("new_target", sa.String(), nullable=True),
        sa.Column("new_status", sa.String(), nullable=True),
        sa.Column("release_id", sa.Integer(), nullable=True),
        sa.Column("action", sa.String(), nullable=False),
        sa.Column("actor", sa.String(), nullable=False),
        sa.Column("at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["dataset_id"], ["datasets.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["release_id"], ["reference_releases.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_dataset_value_map_history_batch_id", "dataset_value_map_history", ["batch_id"]
    )
    op.create_index(
        "ix_value_map_history_dataset_at", "dataset_value_map_history", ["dataset_id", "at"]
    )
    op.add_column("dataset_store_metadata", sa.Column(
        "value_facts", sa.JSON(), nullable=False, server_default="{}"))
    op.add_column("dataset_store_metadata", sa.Column(
        "uns_facts", sa.JSON(), nullable=False, server_default="{}"))
    op.create_index(
        "uq_reference_releases_one_active", "reference_releases",
        ["kind", "name", sa.text("coalesce(organism, '')")],
        unique=True,
        sqlite_where=sa.text("active"), postgresql_where=sa.text("active"),
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index("uq_reference_releases_one_active", table_name="reference_releases")
    with op.batch_alter_table("dataset_store_metadata") as batch:
        batch.drop_column("uns_facts")
        batch.drop_column("value_facts")
    op.drop_index("ix_value_map_history_dataset_at", table_name="dataset_value_map_history")
    op.drop_index("ix_dataset_value_map_history_batch_id", table_name="dataset_value_map_history")
    op.drop_table("dataset_value_map_history")
    op.drop_table("dataset_value_map")
