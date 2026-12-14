"""The role catalog: every role name Cell Explorer knows, with where it is used."""

import re
import uuid
from collections.abc import Iterable
from datetime import datetime
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel
import structlog
from sqlalchemy.exc import IntegrityError
from sqlmodel import col, select
from sqlmodel.ext.asyncio.session import AsyncSession

from cell_explorer_api.config import Settings
from cell_explorer_api.db.models import Dataset, utcnow
from cell_explorer_api.db.user_models import Role, UserAccount, UserRole

if TYPE_CHECKING:
    from cell_explorer_api.auth.admin import AdminActor

log = structlog.get_logger(__name__)
NAME_PATTERN = re.compile(r"^[A-Za-z0-9._:-]{1,100}$")
MAX_DESCRIPTION = 500


class RoleNotFound(Exception):
    """No role has this name."""


class RoleExists(Exception):
    """A role with this name already exists."""


class RoleInUse(Exception):
    """The role can't be deleted; ``reason`` says why."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


class InvalidRole(Exception):
    """The role name or description isn't acceptable."""


class RoleSummary(BaseModel):
    name: str
    description: str | None
    sources: list[Literal["provider", "app"]]
    provider_seen_at: datetime | None
    provider_last_seen_at: datetime | None
    created_at: datetime
    user_count: int
    datasets: list[str]
    is_chat_role: bool
    delete_blocked_reason: str | None


async def register_roles(db: AsyncSession, names: Iterable[str], *, from_provider: bool = False) -> None:
    """Add any missing role names; with ``from_provider`` mark them as seen from the provider.

    Never raises: registration is bookkeeping and must not fail the caller.
    Commits, or rolls back on failure, the session it is given: callers must have
    no pending changes of their own when they call it (or ``sync_roles``).
    """
    wanted = sorted({n for n in names if n})
    if not wanted:
        return
    try:
        for attempt in (1, 2):
            try:
                await _register(db, wanted, from_provider)
                return
            except IntegrityError:
                # A concurrent request inserted the same role; retry sees it.
                await db.rollback()
                if attempt == 2:
                    raise
    except Exception:
        log.warning("roles.register_failed", roles=list(wanted), exc_info=True)
        try:
            await db.rollback()
        except Exception:
            pass


async def _register(db: AsyncSession, names: list[str], from_provider: bool) -> None:
    existing = {r.name: r for r in (await db.exec(select(Role).where(col(Role.name).in_(names)))).all()}
    now = utcnow()
    dirty = False
    for name in names:
        role = existing.get(name)
        if role is None:
            db.add(Role(
                name=name,
                created_at=now,
                provider_seen_at=now if from_provider else None,
                provider_last_seen_at=now if from_provider else None,
            ))
            dirty = True
        elif from_provider:
            if role.provider_seen_at is None:
                role.provider_seen_at = now
            role.provider_last_seen_at = now
            db.add(role)
            dirty = True
    if dirty:
        await db.commit()


async def sync_roles(db: AsyncSession, settings: Settings) -> None:
    """Register admin, the chat role and every role a dataset requires."""
    names = {"admin"}
    if settings.chat_required_role:
        names.add(settings.chat_required_role)
    for required in (await db.exec(select(Dataset.required_roles))).all():
        names.update(required or [])
    await register_roles(db, names)


def delete_blocked_reason(
    name: str, *, chat_role: str | None, user_count: int, datasets: list[str]
) -> str | None:
    if name == "admin":
        return "admin can't be deleted"
    if chat_role and name == chat_role:
        return "used as the chat role"
    if user_count:
        return f"held by {user_count} user(s)"
    if datasets:
        return f"allowed by {len(datasets)} dataset(s): {', '.join(datasets)}"
    return None


async def _usage(db: AsyncSession) -> tuple[dict[str, set[uuid.UUID]], dict[str, list[str]]]:
    """Holders (provider or app) and requiring dataset slugs, per role name."""
    holders: dict[str, set[uuid.UUID]] = {}
    for user_id, roles in (await db.exec(select(UserAccount.id, UserAccount.provider_roles))).all():
        for role in roles or []:
            holders.setdefault(role, set()).add(user_id)
    for user_id, role in (await db.exec(select(UserRole.user_id, UserRole.role))).all():
        holders.setdefault(role, set()).add(user_id)
    datasets: dict[str, list[str]] = {}
    stmt = select(Dataset.slug, Dataset.required_roles).order_by(Dataset.slug)
    for slug, required in (await db.exec(stmt)).all():
        for role in required or []:
            datasets.setdefault(role, []).append(slug)
    return holders, datasets


def _sources(role: Role) -> list[Literal["provider", "app"]]:
    """Where the role comes from; roles never seen from the provider count as app."""
    sources: list[Literal["provider", "app"]] = []
    if role.provider_seen_at:
        sources.append("provider")
    if role.created_in_app or not role.provider_seen_at:
        sources.append("app")
    return sources


def _summary(role: Role, settings: Settings, holders, datasets) -> RoleSummary:
    slugs = datasets.get(role.name, [])
    count = len(holders.get(role.name, ()))
    return RoleSummary(
        name=role.name,
        description=role.description,
        sources=_sources(role),
        provider_seen_at=role.provider_seen_at,
        provider_last_seen_at=role.provider_last_seen_at,
        created_at=role.created_at,
        user_count=count,
        datasets=slugs,
        is_chat_role=bool(settings.chat_required_role) and role.name == settings.chat_required_role,
        delete_blocked_reason=delete_blocked_reason(
            role.name, chat_role=settings.chat_required_role, user_count=count, datasets=slugs
        ),
    )


async def list_roles(db: AsyncSession, settings: Settings) -> list[RoleSummary]:
    await sync_roles(db, settings)
    holders, datasets = await _usage(db)
    roles = (await db.exec(select(Role).order_by(Role.name))).all()
    return [_summary(r, settings, holders, datasets) for r in roles]


async def role_summary(db: AsyncSession, settings: Settings, name: str) -> RoleSummary:
    role = await db.get(Role, name)
    if role is None:
        raise RoleNotFound(name)
    holders, datasets = await _usage(db)
    return _summary(role, settings, holders, datasets)


def _clean_description(description: str | None) -> str | None:
    cleaned = (description or "").strip()
    if len(cleaned) > MAX_DESCRIPTION:
        raise InvalidRole(f"description is longer than {MAX_DESCRIPTION} characters")
    return cleaned or None


async def create_role(db: AsyncSession, actor: "AdminActor", name: str, description: str | None) -> Role:
    if not NAME_PATTERN.fullmatch(name):
        raise InvalidRole("role names are 1-100 characters: letters, digits and . _ : -")
    description = _clean_description(description)
    if await db.get(Role, name) is not None:
        raise RoleExists(name)
    role = Role(name=name, description=description, created_by=actor.user_id, created_in_app=True)
    db.add(role)
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise RoleExists(name) from None
    await db.refresh(role)
    return role


async def update_role(db: AsyncSession, name: str, description: str | None) -> Role:
    role = await db.get(Role, name)
    if role is None:
        raise RoleNotFound(name)
    role.description = _clean_description(description)
    db.add(role)
    await db.commit()
    await db.refresh(role)
    return role


async def delete_role(db: AsyncSession, settings: Settings, name: str) -> None:
    role = await db.get(Role, name)
    if role is None:
        raise RoleNotFound(name)
    holders, datasets = await _usage(db)
    reason = delete_blocked_reason(
        name,
        chat_role=settings.chat_required_role,
        user_count=len(holders.get(name, ())),
        datasets=datasets.get(name, []),
    )
    if reason:
        raise RoleInUse(reason)
    await db.delete(role)
    await db.commit()
