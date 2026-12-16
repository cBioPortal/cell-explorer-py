"""field bindings and the default view belong to a store; stores get versions

Revision ID: a7c3e5f9b1d4
Revises: b9d2f6a8c4e1
Create Date: 2026-12-16 12:00:00.000000

"""
import uuid
from datetime import datetime, timezone
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'a7c3e5f9b1d4'
down_revision: Union[str, Sequence[str], None] = 'b9d2f6a8c4e1'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

datasets_t = sa.table("datasets", sa.column("id", sa.Uuid()), sa.column("default_view", sa.JSON))
stores_t = sa.table(
    "dataset_stores",
    sa.column("id", sa.Uuid()), sa.column("dataset_id", sa.Uuid()),
    sa.column("is_active", sa.Boolean), sa.column("default_view", sa.JSON),
    sa.column("created_at", sa.DateTime()), sa.column("version", sa.Integer),
    sa.column("last_live_at", sa.DateTime()),
)
datasets_counter_t = sa.table(
    "datasets", sa.column("id", sa.Uuid()), sa.column("last_store_version", sa.Integer)
)
bindings_t = sa.table(
    "dataset_field_bindings",
    sa.column("id", sa.Uuid()), sa.column("dataset_id", sa.Uuid()),
    sa.column("store_id", sa.Uuid()), sa.column("field_key", sa.String),
    sa.column("source_column", sa.String), sa.column("constant", sa.String),
)


def upgrade() -> None:
    """Upgrade schema.

    Each binding row and each dataset's default view goes to every store of the
    dataset: the active store keeps the live setup, and an existing draft starts
    from the same copy a newly added store gets.

    `datasets.default_view` and `dataset_field_bindings.dataset_id` stay one
    release for the old pod during a rolling deploy (no longer modelled; the
    original rows keep their dataset_id, copies and new rows leave it null).
    """
    op.add_column("dataset_stores", sa.Column("default_view", sa.JSON(), nullable=True))
    # The copies have no dataset_id and repeat (dataset, field), so both rules go first.
    with op.batch_alter_table("dataset_field_bindings") as batch:
        batch.add_column(sa.Column("store_id", sa.Uuid(), nullable=True))
        batch.alter_column("dataset_id", existing_type=sa.Uuid(), nullable=True)
        batch.drop_constraint("uq_dataset_field_bindings_dataset_field", type_="unique")

    conn = op.get_bind()
    stores: dict = {}  # dataset id -> store ids, the active one first
    for row in conn.execute(
        sa.select(stores_t.c.id, stores_t.c.dataset_id, stores_t.c.is_active)
        .order_by(stores_t.c.is_active.desc())
    ):
        stores.setdefault(row.dataset_id, []).append(row.id)
    copies = []
    for b in conn.execute(sa.select(bindings_t)).all():
        first, *others = stores[b.dataset_id]
        conn.execute(
            bindings_t.update().where(bindings_t.c.id == b.id).values(store_id=first)
        )
        copies += [
            {"id": uuid.uuid4(), "dataset_id": None, "store_id": s,
             "field_key": b.field_key, "source_column": b.source_column, "constant": b.constant}
            for s in others
        ]
    if copies:
        conn.execute(bindings_t.insert(), copies)
    conn.execute(stores_t.update().values(default_view=(
        sa.select(datasets_t.c.default_view)
        .where(datasets_t.c.id == stores_t.c.dataset_id)
        .scalar_subquery()
    )))

    with op.batch_alter_table("dataset_field_bindings") as batch:
        batch.alter_column("store_id", existing_type=sa.Uuid(), nullable=False)
        batch.create_foreign_key(
            "fk_dataset_field_bindings_store_id", "dataset_stores",
            ["store_id"], ["id"], ondelete="CASCADE",
        )
        batch.create_unique_constraint(
            "uq_dataset_field_bindings_store_field", ["store_id", "field_key"]
        )
    # A later contract migration drops datasets.default_view and dataset_field_bindings.dataset_id.

    _add_versions(conn)


def _add_versions(conn) -> None:
    """Number each dataset's stores (v1 = oldest; on a tie the live one first),
    mark the live stores as live now, and start each dataset's counter at its store count."""
    op.add_column("dataset_stores", sa.Column("version", sa.Integer(), nullable=True))
    op.add_column("dataset_stores", sa.Column("last_live_at", sa.DateTime(), nullable=True))
    op.add_column(
        "datasets",
        sa.Column("last_store_version", sa.Integer(), nullable=False, server_default="0"),
    )
    counts: dict = {}
    for row in conn.execute(
        sa.select(stores_t.c.id, stores_t.c.dataset_id).order_by(
            stores_t.c.dataset_id, stores_t.c.created_at,
            stores_t.c.is_active.desc(), stores_t.c.id,
        )
    ):
        counts[row.dataset_id] = counts.get(row.dataset_id, 0) + 1
        conn.execute(
            stores_t.update().where(stores_t.c.id == row.id).values(version=counts[row.dataset_id])
        )
    for dataset_id, n in counts.items():
        conn.execute(
            datasets_counter_t.update()
            .where(datasets_counter_t.c.id == dataset_id)
            .values(last_store_version=n)
        )
    conn.execute(
        stores_t.update().where(stores_t.c.is_active == sa.true()).values(
            # Naive UTC, like every other timestamp the app writes.
            last_live_at=datetime.now(timezone.utc).replace(tzinfo=None)
        )
    )
    with op.batch_alter_table("dataset_stores") as batch:
        batch.alter_column("version", existing_type=sa.Integer(), nullable=False)
        batch.create_unique_constraint(
            "uq_dataset_stores_dataset_version", ["dataset_id", "version"]
        )


def downgrade() -> None:
    """Downgrade schema: the dataset keeps its active store's rows and view; drafts' are lost.

    The retired columns are still there; they are rewritten from the active
    store, so edits made after the upgrade survive.
    """
    with op.batch_alter_table("dataset_stores") as batch:
        batch.drop_constraint("uq_dataset_stores_dataset_version", type_="unique")
        batch.drop_column("last_live_at")
        batch.drop_column("version")
    with op.batch_alter_table("datasets") as batch:
        batch.drop_column("last_store_version")

    conn = op.get_bind()
    active = stores_t.c.is_active == sa.true()
    conn.execute(datasets_t.update().values(default_view=(
        sa.select(stores_t.c.default_view)
        .where(stores_t.c.dataset_id == datasets_t.c.id, active)
        .scalar_subquery()
    )))
    conn.execute(bindings_t.delete().where(
        bindings_t.c.store_id.not_in(sa.select(stores_t.c.id).where(active))
    ))
    conn.execute(bindings_t.update().values(dataset_id=(
        sa.select(stores_t.c.dataset_id)
        .where(stores_t.c.id == bindings_t.c.store_id)
        .scalar_subquery()
    )))

    with op.batch_alter_table("dataset_field_bindings") as batch:
        batch.alter_column("dataset_id", existing_type=sa.Uuid(), nullable=False)
        batch.drop_constraint("uq_dataset_field_bindings_store_field", type_="unique")
        batch.drop_constraint("fk_dataset_field_bindings_store_id", type_="foreignkey")
        batch.drop_column("store_id")
        batch.create_unique_constraint(
            "uq_dataset_field_bindings_dataset_field", ["dataset_id", "field_key"]
        )
    with op.batch_alter_table("dataset_stores") as batch:
        batch.drop_column("default_view")
