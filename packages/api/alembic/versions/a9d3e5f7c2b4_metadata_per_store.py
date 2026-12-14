"""metadata per store

Revision ID: a9d3e5f7c2b4
Revises: f4a8c2d6b1e9
Create Date: 2026-12-13 12:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'a9d3e5f7c2b4'
down_revision: Union[str, Sequence[str], None] = 'f4a8c2d6b1e9'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# Every column the two tables share.
VALUE_COLUMNS = (
    "n_obs", "n_vars", "zarr_version", "obsm_keys", "obs_columns", "var_columns",
    "obs_facets", "layers", "x_dtype", "x_encoding", "strata", "fetched_at",
    "last_attempt_at", "status", "error",
)
COLUMN_LIST = ", ".join(VALUE_COLUMNS)
SELECT_LIST = ", ".join(f"m.{c}" for c in VALUE_COLUMNS)


def _metadata_columns() -> list[sa.Column]:
    return [
        sa.Column("n_obs", sa.Integer(), nullable=True),
        sa.Column("n_vars", sa.Integer(), nullable=True),
        sa.Column("zarr_version", sa.Integer(), nullable=True),
        sa.Column("obsm_keys", sa.JSON(), nullable=True),
        sa.Column("obs_columns", sa.JSON(), nullable=True),
        sa.Column("var_columns", sa.JSON(), nullable=True),
        sa.Column("obs_facets", sa.JSON(), nullable=True),
        sa.Column("layers", sa.JSON(), nullable=True),
        sa.Column("x_dtype", sa.String(), nullable=True),
        sa.Column("x_encoding", sa.String(), nullable=True),
        sa.Column("strata", sa.JSON(), nullable=True),
        sa.Column("fetched_at", sa.DateTime(), nullable=True),
        sa.Column("last_attempt_at", sa.DateTime(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("error", sa.String(), nullable=True),
    ]


def upgrade() -> None:
    """Upgrade schema.

    Expand only: dataset_metadata stays (out of the models) so a replica still
    on the previous image keeps serving during a rolling deploy. It is dropped
    with the datasets.path/datasource_id mirror in the later contract migration.
    """
    op.create_table(
        "dataset_store_metadata",
        sa.Column("store_id", sa.Uuid(), nullable=False),
        *_metadata_columns(),
        sa.Column("obsm_ncols", sa.JSON(), nullable=False, server_default="{}"),
        sa.ForeignKeyConstraint(["store_id"], ["dataset_stores.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("store_id"),
    )
    # obsm_ncols is left to its default: it fills in on the next harvest.
    op.execute(
        f"INSERT INTO dataset_store_metadata (store_id, {COLUMN_LIST}) "
        f"SELECT s.id, {SELECT_LIST} "
        "FROM dataset_metadata m "
        "JOIN dataset_stores s ON s.dataset_id = m.dataset_id AND s.is_active"
    )


def downgrade() -> None:
    """Downgrade schema.

    dataset_metadata was kept, but it went stale while the new image ran:
    replace its rows with each dataset's active store metadata.
    """
    op.execute("DELETE FROM dataset_metadata")
    op.execute(
        f"INSERT INTO dataset_metadata (dataset_id, {COLUMN_LIST}) "
        f"SELECT s.dataset_id, {SELECT_LIST} "
        "FROM dataset_store_metadata m "
        "JOIN dataset_stores s ON s.id = m.store_id AND s.is_active"
    )
    op.drop_table("dataset_store_metadata")
