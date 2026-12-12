"""Admin endpoints for users: listing, detail, audit, access report, app role
grants, disabling, and MCP revocation."""

import json
import uuid
from collections.abc import Awaitable
from datetime import datetime
from typing import Literal, TypeVar

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel
from sqlalchemy import String, cast, func, or_
from sqlmodel import col, select
from sqlmodel.ext.asyncio.session import AsyncSession

from cell_explorer_api.auth.admin import AdminActor, require_admin
from cell_explorer_api.db import get_db
from cell_explorer_api.db.models import utcnow
from cell_explorer_api.db.oauth_models import OAuthGrant
from cell_explorer_api.db.user_models import UserAccount, UserAudit, UserRole
from cell_explorer_api.services import roles as role_service
from cell_explorer_api.services import users
from cell_explorer_api.services.access_report import build_access_report

# Each route also takes ``actor``; FastAPI runs require_admin once per request.
router = APIRouter(prefix="/admin", tags=["admin"], dependencies=[Depends(require_admin)])

T = TypeVar("T")


class RolesBody(BaseModel):
    roles: list[str]


class RolesResponse(BaseModel):
    roles: list[str]


class RoleListResponse(BaseModel):
    roles: list[role_service.RoleSummary]


class RoleCreate(BaseModel):
    name: str
    description: str | None = None


class RoleUpdate(BaseModel):
    description: str | None


class RevokedResponse(BaseModel):
    revoked: int


class UserListItem(BaseModel):
    id: uuid.UUID
    name: str | None
    email: str | None
    kind: Literal["person", "service"]
    provider_sub: str | None
    roles: list[str]  # effective: provider and app roles together
    provider_roles: list[str]
    app_roles: list[str]
    last_seen_at: datetime
    disabled_at: datetime | None


class UserListResponse(BaseModel):
    users: list[UserListItem]
    total: int


class AppGrant(BaseModel):
    role: str
    granted_by: uuid.UUID | None
    granted_at: datetime


class McpGrant(BaseModel):
    id: uuid.UUID
    client_id: str
    created_at: datetime
    expires_at: datetime


class AuditEntry(BaseModel):
    id: uuid.UUID
    at: datetime
    actor_user_id: uuid.UUID | None
    actor_label: str | None
    action: str
    target_user_id: uuid.UUID
    detail: dict


class AuditResponse(BaseModel):
    entries: list[AuditEntry]
    total: int


class UserDetail(UserListItem):
    issuer: str | None  # the identity provider this account signs in through
    provider_roles_seen_at: datetime | None
    first_seen_at: datetime
    app_grants: list[AppGrant]
    mcp_grants: list[McpGrant]  # active only
    audit: list[AuditEntry]  # latest first


class AccessReportUser(BaseModel):
    id: uuid.UUID
    status: Literal["active", "disabled"]
    roles: list[str]
    role_sources: dict[str, list[str]]
    provider_roles_seen_at: datetime | None


class DatasetAccess(BaseModel):
    slug: str
    name: str
    allowed: bool
    reason: str


class ChatAccess(BaseModel):
    allowed: bool
    reason: str | None


class AccessReport(BaseModel):
    user: AccessReportUser
    datasets: list[DatasetAccess]
    chat: ChatAccess


DETAIL_AUDIT_LIMIT = 20


async def _run(change: Awaitable[T]) -> T:
    """Await a users service change, mapping its errors to HTTP responses."""
    try:
        return await change
    except users.UserNotFound:
        raise HTTPException(404, "User not found") from None
    except users.GuardViolation as exc:
        raise HTTPException(422, str(exc)) from None
    except role_service.RoleNotFound:
        raise HTTPException(404, "Role not found") from None
    except role_service.RoleExists:
        raise HTTPException(409, "Role already exists") from None
    except role_service.RoleInUse as exc:
        raise HTTPException(409, exc.reason) from None
    except role_service.InvalidRole as exc:
        raise HTTPException(422, str(exc)) from None


def _list_item(account: UserAccount, app_roles: list[str]) -> UserListItem:
    return UserListItem(
        id=account.id,
        name=account.name,
        email=account.email,
        kind=account.kind,
        provider_sub=account.provider_sub,
        roles=sorted(set(account.provider_roles) | set(app_roles)),
        provider_roles=sorted(account.provider_roles),
        app_roles=sorted(app_roles),
        last_seen_at=account.last_seen_at,
        disabled_at=account.disabled_at,
    )


def _has_role(role: str):
    """Users holding ``role`` from the provider or through an app grant."""
    granted = select(UserRole.user_id).where(UserRole.role == role)
    # provider_roles is a JSON array; match the role's JSON string as a whole element.
    in_provider = cast(UserAccount.provider_roles, String).contains(json.dumps(role), autoescape=True)
    return or_(col(UserAccount.id).in_(granted), in_provider)


async def _user_detail(db: AsyncSession, account: UserAccount) -> UserDetail:
    roles_stmt = select(UserRole).where(UserRole.user_id == account.id).order_by(UserRole.role)
    app_grants = list((await db.exec(roles_stmt)).all())
    grants_stmt = (
        select(OAuthGrant)
        .where(
            OAuthGrant.user_sub == account.provider_sub,
            col(OAuthGrant.user_sub).is_not(None),
            col(OAuthGrant.revoked_at).is_(None),
            col(OAuthGrant.expires_at) > utcnow(),
        )
        .order_by(col(OAuthGrant.created_at).desc())
    )
    audit_stmt = (
        select(UserAudit)
        .where(UserAudit.target_user_id == account.id)
        .order_by(col(UserAudit.at).desc())
        .limit(DETAIL_AUDIT_LIMIT)
    )
    item = _list_item(account, [g.role for g in app_grants])
    return UserDetail(
        **item.model_dump(),
        issuer=account.issuer,
        provider_roles_seen_at=account.provider_roles_seen_at,
        first_seen_at=account.first_seen_at,
        app_grants=[AppGrant.model_validate(g, from_attributes=True) for g in app_grants],
        mcp_grants=[McpGrant.model_validate(g, from_attributes=True) for g in (await db.exec(grants_stmt)).all()],
        audit=[AuditEntry.model_validate(e, from_attributes=True) for e in (await db.exec(audit_stmt)).all()],
    )


@router.get("/users", response_model=UserListResponse)
async def list_users(
    q: str | None = None,
    disabled: bool | None = None,
    role: str | None = None,
    kind: Literal["person", "service"] | None = None,
    offset: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=200),
    actor: AdminActor = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    """Users, most recently seen first; ``q`` matches name, email or subject."""
    filters = []
    if q:
        filters.append(or_(*(
            col(field).icontains(q, autoescape=True)
            for field in (UserAccount.name, UserAccount.email, UserAccount.provider_sub)
        )))
    if disabled is not None:
        disabled_at = col(UserAccount.disabled_at)
        filters.append(disabled_at.is_not(None) if disabled else disabled_at.is_(None))
    if role:
        filters.append(_has_role(role))
    if kind:
        filters.append(UserAccount.kind == kind)

    total = (await db.exec(select(func.count()).select_from(UserAccount).where(*filters))).one()
    page_stmt = (
        select(UserAccount)
        .where(*filters)
        .order_by(col(UserAccount.last_seen_at).desc(), col(UserAccount.id))
        .offset(offset)
        .limit(limit)
    )
    page = list((await db.exec(page_stmt)).all())
    # One query for the whole page's app roles.
    app_roles: dict[uuid.UUID, list[str]] = {}
    if page:
        roles_stmt = select(UserRole.user_id, UserRole.role).where(col(UserRole.user_id).in_([a.id for a in page]))
        for user_id, granted in (await db.exec(roles_stmt)).all():
            app_roles.setdefault(user_id, []).append(granted)
    return UserListResponse(
        users=[_list_item(a, app_roles.get(a.id, [])) for a in page],
        total=total,
    )


@router.get("/users/{user_id}", response_model=UserDetail)
async def get_user(
    user_id: uuid.UUID,
    actor: AdminActor = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    return await _user_detail(db, await _run(users._get_account(db, user_id)))


@router.get("/users/{user_id}/access", response_model=AccessReport)
async def user_access(
    user_id: uuid.UUID,
    request: Request,
    actor: AdminActor = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    """Whether the user can open each dataset and use chat, and why."""
    account = await _run(users._get_account(db, user_id))
    return AccessReport.model_validate(await build_access_report(db, request.app.state.settings, account))


@router.get("/audit", response_model=AuditResponse)
async def list_audit(
    target_user_id: uuid.UUID | None = None,
    actor_user_id: uuid.UUID | None = None,
    action: str | None = None,
    offset: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=200),
    actor: AdminActor = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    """Role and access changes, newest first."""
    filters = []
    if target_user_id is not None:
        filters.append(UserAudit.target_user_id == target_user_id)
    if actor_user_id is not None:
        filters.append(UserAudit.actor_user_id == actor_user_id)
    if action:
        filters.append(UserAudit.action == action)
    total = (await db.exec(select(func.count()).select_from(UserAudit).where(*filters))).one()
    stmt = (
        select(UserAudit)
        .where(*filters)
        .order_by(col(UserAudit.at).desc(), col(UserAudit.id))
        .offset(offset)
        .limit(limit)
    )
    return AuditResponse(
        entries=[AuditEntry.model_validate(e, from_attributes=True) for e in (await db.exec(stmt)).all()],
        total=total,
    )


@router.get("/roles/grantable", response_model=RolesResponse)
async def grantable_roles(
    request: Request,
    actor: AdminActor = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    return RolesResponse(roles=await users.grantable_roles(db, request.app.state.settings))


@router.get("/roles", response_model=RoleListResponse)
async def list_roles(
    request: Request,
    actor: AdminActor = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    return RoleListResponse(roles=await role_service.list_roles(db, request.app.state.settings))


@router.post("/roles", response_model=role_service.RoleSummary, status_code=201)
async def create_role(
    body: RoleCreate,
    request: Request,
    actor: AdminActor = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    role = await _run(role_service.create_role(db, actor, body.name, body.description))
    return await role_service.role_summary(db, request.app.state.settings, role.name)


@router.put("/roles/{name:path}", response_model=role_service.RoleSummary)
async def update_role(
    name: str,
    body: RoleUpdate,
    request: Request,
    actor: AdminActor = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    role = await _run(role_service.update_role(db, name, body.description))
    return await role_service.role_summary(db, request.app.state.settings, role.name)


@router.delete("/roles/{name:path}", status_code=204)
async def delete_role(
    name: str,
    request: Request,
    actor: AdminActor = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    await _run(role_service.delete_role(db, request.app.state.settings, name))
    return Response(status_code=204)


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


@router.post("/users/{user_id}/disable", response_model=UserDetail)
async def disable_user(
    user_id: uuid.UUID,
    actor: AdminActor = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    return await _user_detail(db, await _run(users.set_disabled(db, actor, user_id, True)))


@router.post("/users/{user_id}/enable", response_model=UserDetail)
async def enable_user(
    user_id: uuid.UUID,
    actor: AdminActor = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    return await _user_detail(db, await _run(users.set_disabled(db, actor, user_id, False)))


@router.post("/users/{user_id}/revoke-mcp", response_model=RevokedResponse)
async def revoke_mcp(
    user_id: uuid.UUID,
    actor: AdminActor = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    return RevokedResponse(revoked=await _run(users.revoke_mcp(db, actor, user_id)))
