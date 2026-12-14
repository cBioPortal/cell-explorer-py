"""Local users, their granted roles, and an audit trail of role/access changes."""

import uuid
from datetime import datetime

from sqlalchemy import CheckConstraint, UniqueConstraint, false
from sqlmodel import JSON, Column, Field, SQLModel

from cell_explorer_api.db.models import utcnow


USER_KINDS = ("person", "service")


class Role(SQLModel, table=True):
    """A role name known to Cell Explorer, whether granted locally or seen from the provider."""

    __tablename__ = "roles"

    name: str = Field(primary_key=True)
    description: str | None = None
    created_at: datetime = Field(default_factory=utcnow)
    created_by: uuid.UUID | None = None
    provider_seen_at: datetime | None = None  # first seen from the provider
    provider_last_seen_at: datetime | None = None
    created_in_app: bool = Field(default=False, sa_column_kwargs={"server_default": false()})


class UserAccount(SQLModel, table=True):
    """A user known to Cell Explorer: a person keyed by identity-provider issuer + subject, or a service."""

    __tablename__ = "users"
    __table_args__ = (
        UniqueConstraint("issuer", "provider_sub", name="uq_users_issuer_sub"),
        CheckConstraint("kind IN ('person', 'service')", name="ck_users_kind"),
    )

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    kind: str = Field(default="person", sa_column_kwargs={"server_default": "person"})
    issuer: str | None = None
    provider_sub: str | None = None
    name: str | None = None
    email: str | None = None
    provider_roles: list[str] = Field(default_factory=list, sa_column=Column(JSON))
    provider_roles_seen_at: datetime | None = None
    first_seen_at: datetime = Field(default_factory=utcnow)
    last_seen_at: datetime = Field(default_factory=utcnow)
    disabled_at: datetime | None = None
    disabled_by: uuid.UUID | None = None


class UserRole(SQLModel, table=True):
    """A role granted to a user inside Cell Explorer."""

    __tablename__ = "user_roles"
    __table_args__ = (UniqueConstraint("user_id", "role", name="uq_user_roles_user_role"),)

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    user_id: uuid.UUID = Field(foreign_key="users.id", index=True, ondelete="CASCADE")
    role: str
    granted_by: uuid.UUID | None = None
    granted_at: datetime = Field(default_factory=utcnow)


class UserAudit(SQLModel, table=True):
    """One role or access change, kept after the user it concerns is gone."""

    __tablename__ = "user_audit"

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    at: datetime = Field(default_factory=utcnow, index=True)
    actor_user_id: uuid.UUID | None = None
    actor_label: str | None = None
    action: str
    target_user_id: uuid.UUID = Field(index=True)
    detail: dict = Field(default_factory=dict, sa_column=Column(JSON))
