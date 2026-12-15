"""add reference release, ontology term and term ancestor tables

Revision ID: c5e7a9b1d3f2
Revises: d1f3a5c7e9b2
Create Date: 2026-12-14 15:00:00.000000

"""
from datetime import datetime, timezone
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'c5e7a9b1d3f2'
down_revision: Union[str, Sequence[str], None] = 'd1f3a5c7e9b2'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# Frozen copy of the vendored files at this revision: (kind, name, organism, version).
RELEASES = [
    ("ontology", "CL", None, "v2026-03-26"),
    ("ontology", "UBERON", None, "v2026-04-01"),
    ("ontology", "MONDO", None, "v2026-05-05"),
    ("ontology", "EFO", None, "v3.90.0"),
    ("ontology", "PATO", None, "v2025-05-14"),
    ("ontology", "HsapDv", None, "v2025-01-23"),
    ("ontology", "MmusDv", None, "v2025-01-23"),
    ("ontology", "OncoTree", None, "oncotree_2026_11_20"),
    ("genes", "GENCODE", "human", "v44"),
    ("genes", "GENCODE", "mouse", "vM33"),
]


def upgrade() -> None:
    """Upgrade schema."""
    releases = op.create_table(
        "reference_releases",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("organism", sa.String(), nullable=True),
        sa.Column("version", sa.String(), nullable=False),
        sa.Column("active", sa.Boolean(), nullable=False),
        sa.Column("loaded_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("kind", "name", "organism", "version", name="uq_reference_releases_version"),
    )
    op.create_table(
        "ontology_terms",
        sa.Column("release_id", sa.Integer(), nullable=False),
        sa.Column("term_id", sa.String(), nullable=False),
        sa.Column("label", sa.String(), nullable=False),
        sa.Column("deprecated", sa.Boolean(), nullable=False),
        sa.Column("replaced_by", sa.String(), nullable=True),
        sa.ForeignKeyConstraint(["release_id"], ["reference_releases.id"]),
        sa.PrimaryKeyConstraint("release_id", "term_id"),
    )
    op.create_table(
        "term_ancestors",
        sa.Column("release_id", sa.Integer(), nullable=False),
        sa.Column("term_id", sa.String(), nullable=False),
        sa.Column("ancestor_id", sa.String(), nullable=False),
        sa.ForeignKeyConstraint(["release_id"], ["reference_releases.id"]),
        sa.PrimaryKeyConstraint("release_id", "term_id", "ancestor_id"),
    )
    op.create_index(
        "ix_term_ancestors_ancestor_term", "term_ancestors", ["ancestor_id", "term_id"]
    )

    now = datetime.now(timezone.utc).replace(tzinfo=None)
    op.bulk_insert(releases, [
        {"kind": kind, "name": name, "organism": organism, "version": version,
         "active": True, "loaded_at": now}
        for kind, name, organism, version in RELEASES
    ])


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index("ix_term_ancestors_ancestor_term", table_name="term_ancestors")
    op.drop_table("term_ancestors")
    op.drop_table("ontology_terms")
    op.drop_table("reference_releases")
