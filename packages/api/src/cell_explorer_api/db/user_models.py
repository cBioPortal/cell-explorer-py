"""Local users, their granted roles, and an audit trail of role/access changes."""

import uuid
from datetime import datetime

from sqlalchemy import UniqueConstraint
from sqlmodel import JSON, Column, Field, SQLModel

from cell_explorer_api.db.models import utcnow


class UserAccount(SQLModel, table=True):
    """A person known to Cell Explorer, keyed by identity-provider issuer + subject."""

    __tablename__ = "users"
    __table_args__ = (UniqueConstraint("issuer", "provider_sub", name="uq_users_issuer_sub"),)

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    issuer: str
    provider_sub: str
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
