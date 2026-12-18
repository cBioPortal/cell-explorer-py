"""add dataset stores

Revision ID: f4a8c2d6b1e9
Revises: a7c3e5d9b1f2
Create Date: 2026-12-13 10:00:00.000000

"""
import uuid
from datetime import datetime, timezone
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'f4a8c2d6b1e9'
down_revision: Union[str, Sequence[str], None] = 'a7c3e5d9b1f2'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    stores = op.create_table(
        "dataset_stores",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("dataset_id", sa.Uuid(), nullable=False),
        sa.Column("datasource_id", sa.Uuid(), nullable=False),
        sa.Column("path", sa.String(), nullable=False),
        sa.Column("label", sa.String(), nullable=True),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column("descriptor_overrides", sa.JSON(), nullable=False, server_default="{}"),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["dataset_id"], ["datasets.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["datasource_id"], ["datasources.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "dataset_id", "datasource_id", "path", name="uq_dataset_stores_location"
        ),
    )
    op.create_index("ix_dataset_stores_dataset_id", "dataset_stores", ["dataset_id"])
    op.create_index(
        "uq_dataset_stores_one_active",
        "dataset_stores",
        ["dataset_id"],
        unique=True,
        sqlite_where=sa.text("is_active"),
        postgresql_where=sa.text("is_active"),
    )

    bind = op.get_bind()
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    datasets = sa.table(
        "datasets",
        sa.column("id", sa.Uuid()),
        sa.column("datasource_id", sa.Uuid()),
        sa.column("path", sa.String()),
    )
    rows = bind.execute(sa.select(datasets.c.id, datasets.c.datasource_id, datasets.c.path)).fetchall()
    if rows:
        op.bulk_insert(
            stores,
            [
                {
                    "id": uuid.uuid4(),
                    "dataset_id": row[0],
                    "datasource_id": row[1],
                    "path": row[2],
                    "label": None,
                    "is_active": True,
                    "descriptor_overrides": {},
                    "created_at": now,
                    "updated_at": now,
                }
                for row in rows
            ],
        )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index("uq_dataset_stores_one_active", table_name="dataset_stores")
    op.drop_index("ix_dataset_stores_dataset_id", table_name="dataset_stores")
    op.drop_table("dataset_stores")
