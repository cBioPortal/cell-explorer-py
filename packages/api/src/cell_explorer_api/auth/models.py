"""Authentication models."""

import uuid

from pydantic import BaseModel


class User(BaseModel):
    """User identity decoded from a Keycloak JWT."""

    sub: str
    name: str | None = None
    email: str | None = None
    roles: list[str] = []
    # Set when the caller authenticated with an MCP API token.
    via_mcp: bool = False
    # The stored user's id, once resolved against the users table.
    id: uuid.UUID | None = None
    # Where each role came from: a sorted subset of ["app", "provider"].
    role_sources: dict[str, list[str]] = {}
