"""add roles and user kind

Revision ID: a7c3e5d9b1f2
Revises: f4b1c8d2e9a3
Create Date: 2026-12-12 10:00:00.000000

"""
from datetime import datetime, timezone
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
import sqlmodel


# revision identifiers, used by Alembic.
revision: str = 'a7c3e5d9b1f2'
down_revision: Union[str, Sequence[str], None] = 'f4b1c8d2e9a3'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_users = sa.table(
    'users',
    sa.column('provider_roles', sa.JSON()),
    sa.column('provider_roles_seen_at', sa.DateTime()),
)
_user_roles = sa.table('user_roles', sa.column('role', sa.String()))
_datasets = sa.table('datasets', sa.column('required_roles', sa.JSON()))
_roles = sa.table(
    'roles',
    sa.column('name', sa.String()),
    sa.column('created_at', sa.DateTime()),
    sa.column('provider_seen_at', sa.DateTime()),
    sa.column('provider_last_seen_at', sa.DateTime()),
    sa.column('created_in_app', sa.Boolean()),
)


def _backfill_roles() -> None:
    """Seed `roles` with every role name already in use."""
    bind = op.get_bind()
    provider_seen: dict[str, datetime | None] = {}
    provider_last: dict[str, datetime | None] = {}
    for provider_roles, seen_at in bind.execute(sa.select(_users.c.provider_roles, _users.c.provider_roles_seen_at)):
        for name in provider_roles or []:
            earliest = provider_seen.get(name)
            if name not in provider_seen or (seen_at is not None and (earliest is None or seen_at < earliest)):
                provider_seen[name] = seen_at
            latest = provider_last.get(name)
            if name not in provider_last or (seen_at is not None and (latest is None or seen_at > latest)):
                provider_last[name] = seen_at
    names = set(provider_seen)
    names.update(r for (r,) in bind.execute(sa.select(_user_roles.c.role).distinct()))
    for (required,) in bind.execute(sa.select(_datasets.c.required_roles)):
        names.update(required or [])
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    if names:
        op.bulk_insert(_roles, [
            {'name': n, 'created_at': now, 'provider_seen_at': provider_seen.get(n),
             'provider_last_seen_at': provider_last.get(n), 'created_in_app': False}
            for n in sorted(names)
        ])


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table('roles',
    sa.Column('name', sqlmodel.sql.sqltypes.AutoString(), nullable=False),
    sa.Column('description', sqlmodel.sql.sqltypes.AutoString(), nullable=True),
    sa.Column('created_at', sa.DateTime(), nullable=False),
    sa.Column('created_by', sa.Uuid(), nullable=True),
    sa.Column('provider_seen_at', sa.DateTime(), nullable=True),
    sa.Column('provider_last_seen_at', sa.DateTime(), nullable=True),
    sa.Column('created_in_app', sa.Boolean(), server_default=sa.false(), nullable=False),
    sa.PrimaryKeyConstraint('name')
    )
    with op.batch_alter_table('users', schema=None) as batch_op:
        batch_op.add_column(sa.Column('kind', sa.String(), server_default='person', nullable=False))
        batch_op.create_check_constraint('ck_users_kind', "kind IN ('person', 'service')")
        batch_op.alter_column('issuer', existing_type=sqlmodel.sql.sqltypes.AutoString(), nullable=True)
        batch_op.alter_column('provider_sub', existing_type=sqlmodel.sql.sqltypes.AutoString(), nullable=True)
    _backfill_roles()


def downgrade() -> None:
    """Downgrade schema."""
    bind = op.get_bind()
    orphans = bind.execute(sa.text(
        "SELECT COUNT(*) FROM users WHERE issuer IS NULL OR provider_sub IS NULL"
    )).scalar_one()
    if orphans:
        raise RuntimeError(
            f"Cannot downgrade: {orphans} user(s) have no issuer/provider_sub (service accounts). "
            "Delete them first."
        )
    with op.batch_alter_table('users', schema=None) as batch_op:
        batch_op.alter_column('provider_sub', existing_type=sqlmodel.sql.sqltypes.AutoString(), nullable=False)
        batch_op.alter_column('issuer', existing_type=sqlmodel.sql.sqltypes.AutoString(), nullable=False)
        batch_op.drop_constraint('ck_users_kind', type_='check')
        batch_op.drop_column('kind')
    op.drop_table('roles')
