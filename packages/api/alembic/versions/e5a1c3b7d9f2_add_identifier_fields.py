"""add donor_id and sample_id schema fields

Revision ID: e5a1c3b7d9f2
Revises: d4f0b6a8c2e5
Create Date: 2026-12-18 10:00:00.000000

"""
from datetime import datetime, timezone
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'e5a1c3b7d9f2'
down_revision: Union[str, Sequence[str], None] = 'd4f0b6a8c2e5'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# (key, label, canonical). Frozen here on purpose; tests compare it, with the seed, to SCHEMA_FIELDS.
NEW_FIELDS = (
    ("donor_id", "Donor ID", "donor_id"),
    ("sample_id", "Sample ID", "sample_id"),
)

fields_t = sa.table(
    "fields",
    sa.column("key", sa.String), sa.column("label", sa.String), sa.column("kind", sa.String),
    sa.column("canonical", sa.String), sa.column("suggested", sa.JSON),
    sa.column("description", sa.String),
    sa.column("created_at", sa.DateTime), sa.column("updated_at", sa.DateTime),
)
bindings_t = sa.table("dataset_field_bindings", sa.column("field_key", sa.String))


def upgrade() -> None:
    """Upgrade schema."""
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    op.bulk_insert(
        fields_t,
        [
            {"key": key, "label": label, "kind": "schema", "canonical": canonical,
             "suggested": [], "description": None, "created_at": now, "updated_at": now}
            for key, label, canonical in NEW_FIELDS
        ],
    )


def downgrade() -> None:
    """Downgrade schema."""
    keys = [key for key, _, _ in NEW_FIELDS]
    op.execute(bindings_t.delete().where(bindings_t.c.field_key.in_(keys)))
    op.execute(fields_t.delete().where(fields_t.c.key.in_(keys)))
