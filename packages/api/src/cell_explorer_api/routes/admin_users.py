"""Admin endpoints for users: app role grants, disabling, and MCP revocation."""

import uuid
from collections.abc import Awaitable
from datetime import datetime
from typing import TypeVar

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel
from sqlmodel.ext.asyncio.session import AsyncSession

from cell_explorer_api.auth.admin import AdminActor, require_admin
from cell_explorer_api.db import get_db
from cell_explorer_api.services import users

router = APIRouter(prefix="/admin", tags=["admin"])

T = TypeVar("T")


class RolesBody(BaseModel):
    roles: list[str]


class RolesResponse(BaseModel):
    roles: list[str]


class DisabledResponse(BaseModel):
    id: uuid.UUID
    disabled_at: datetime | None


class RevokedResponse(BaseModel):
    revoked: int


async def _run(change: Awaitable[T]) -> T:
    """Await a users service change, mapping its errors to HTTP responses."""
    try:
        return await change
    except users.UserNotFound:
        raise HTTPException(404, "User not found") from None
    except users.GuardViolation as exc:
        raise HTTPException(422, str(exc)) from None


@router.get("/roles/grantable", response_model=RolesResponse)
async def grantable_roles(
    request: Request,
    actor: AdminActor = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    return RolesResponse(roles=await users.grantable_roles(db, request.app.state.settings))


@router.put("/users/{user_id}/roles", response_model=RolesResponse)
async def set_roles(
    user_id: uuid.UUID,
    body: RolesBody,
    request: Request,
    actor: AdminActor = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    settings = request.app.state.settings
    return RolesResponse(roles=await _run(users.set_app_roles(db, actor, user_id, body.roles, settings)))


@router.post("/users/{user_id}/disable", response_model=DisabledResponse)
async def disable_user(
    user_id: uuid.UUID,
    actor: AdminActor = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    account = await _run(users.set_disabled(db, actor, user_id, True))
    return DisabledResponse(id=account.id, disabled_at=account.disabled_at)


@router.post("/users/{user_id}/enable", response_model=DisabledResponse)
async def enable_user(
    user_id: uuid.UUID,
    actor: AdminActor = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    account = await _run(users.set_disabled(db, actor, user_id, False))
    return DisabledResponse(id=account.id, disabled_at=account.disabled_at)


@router.post("/users/{user_id}/revoke-mcp", response_model=RevokedResponse)
async def revoke_mcp(
    user_id: uuid.UUID,
    actor: AdminActor = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    return RevokedResponse(revoked=await _run(users.revoke_mcp(db, actor, user_id)))
