"""Resolve request identities against stored users.

Effective roles are the provider's roles (from the token, or for MCP callers the
ones last stored) together with the roles granted inside Cell Explorer.
"""

import time
import uuid
from datetime import datetime, timedelta
from typing import TYPE_CHECKING

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine
from sqlmodel import col, select
from sqlmodel.ext.asyncio.session import AsyncSession

from cell_explorer_api.auth.models import User
from cell_explorer_api.config import Settings
from cell_explorer_api.db.models import utcnow
from cell_explorer_api.db.oauth_models import OAuthGrant
from cell_explorer_api.db.user_models import Role, UserAccount, UserAudit, UserRole
from cell_explorer_api.services import oauth_store
from cell_explorer_api.services.roles import register_roles, sync_roles

if TYPE_CHECKING:
    # auth.admin imports this module, so only for type checking.
    from cell_explorer_api.auth.admin import AdminActor

# Unchanged claims refresh last_seen_at at most this often.
LAST_SEEN_REFRESH = timedelta(minutes=10)

# Per replica: (issuer, sub) -> (expires_monotonic, user_id, disabled, app_roles).
_cache: dict[tuple[str, str], tuple[float, uuid.UUID, bool, list[str]]] = {}


class AccountDisabled(Exception):
    """The person's account has been disabled by an admin."""


class UserNotFound(Exception):
    """No stored user has this id."""


class GuardViolation(Exception):
    """An admin change that isn't allowed, e.g. disabling yourself."""


def invalidate(issuer: str, sub: str) -> None:
    """Drop this replica's cached entry for one user."""
    _cache.pop((issuer, sub), None)


async def resolve_person(engine: AsyncEngine, settings: Settings, token_user: User) -> User:
    """Return the token's user with effective roles; create or refresh their row."""
    issuer = _issuer(settings)
    key = (issuer, token_user.sub)
    cached = _cache.get(key) if settings.user_cache_ttl_seconds > 0 else None
    if cached is not None and cached[0] > time.monotonic():
        _, user_id, disabled, app_roles = cached
    else:
        async with AsyncSession(engine, expire_on_commit=False) as db:
            account = await _find_account(db, issuer, token_user.sub)
            register = False
            if account is None:
                account = await _insert_account(db, _new_account(issuer, token_user))
                register = True
            elif account.disabled_at is None:
                register = await _refresh_account(db, account, token_user)
            user_id, disabled = account.id, account.disabled_at is not None
            app_roles = await _app_roles(db, user_id)
            if register:
                # Last: a rollback inside registration expires the loaded account.
                await register_roles(db, token_user.roles, from_provider=True)
        if settings.user_cache_ttl_seconds > 0:
            expires = time.monotonic() + settings.user_cache_ttl_seconds
            _cache[key] = (expires, user_id, disabled, app_roles)
    if disabled:
        raise AccountDisabled(token_user.sub)
    roles, role_sources = _merge(token_user.roles, app_roles)
    return token_user.model_copy(update={"id": user_id, "roles": roles, "role_sources": role_sources})


async def find_user_id(engine: AsyncEngine, settings: Settings, sub: str) -> uuid.UUID | None:
    """The stored user's id for a provider subject, or None; never creates a row."""
    async with AsyncSession(engine) as db:
        account = await _find_account(db, _issuer(settings), sub)
        return account.id if account else None


async def resolve_mcp_caller(engine: AsyncEngine, settings: Settings, grant: OAuthGrant) -> User | None:
    """The grant's user with live effective roles (not the grant's snapshot); None if disabled."""
    issuer = _issuer(settings)
    async with AsyncSession(engine, expire_on_commit=False) as db:
        account = await _find_account(db, issuer, grant.user_sub)
        created = False
        if account is None:
            account = await _insert_account(db, _account_from_grant(issuer, grant))
            created = True
        if account.disabled_at is not None:
            return None
        user = await effective_user(db, account)
        if created:
            await register_roles(db, account.provider_roles, from_provider=True)
    return user.model_copy(update={"via_mcp": True})


async def effective_user(db: AsyncSession, app_user: UserAccount) -> User:
    """A stored user with provider roles from the row merged with app grants, disabled or not."""
    roles, role_sources = _merge(app_user.provider_roles, await _app_roles(db, app_user.id))
    return User(
        sub=app_user.provider_sub or f"service:{app_user.id}",
        name=app_user.name,
        email=app_user.email,
        roles=roles,
        role_sources=role_sources,
        id=app_user.id,
    )


async def grantable_roles(db: AsyncSession, settings: Settings) -> list[str]:
    """Roles an admin may newly grant: every registered role."""
    await sync_roles(db, settings)
    return list((await db.exec(select(Role.name).order_by(Role.name))).all())


async def set_app_roles(
    db: AsyncSession, actor: "AdminActor", user_id: uuid.UUID, roles: list[str], settings: Settings
) -> list[str]:
    """Make the user's app grants exactly ``roles``; audit each role added or removed."""
    account = await _get_account(db, user_id)
    key = (account.issuer, account.provider_sub)  # before role sync commits and expires it
    current = set(await _app_roles(db, user_id))
    wanted = set(roles)
    added, removed = sorted(wanted - current), sorted(current - wanted)
    # Only new grants must be grantable: a kept role may since have fallen out of use.
    # grantable_roles syncs roles and commits, so call it before adding anything to db.
    unknown = set(added) - set(await grantable_roles(db, settings))
    if unknown:
        raise GuardViolation(f"not grantable: {', '.join(sorted(unknown))}")
    if "admin" in removed and actor.user_id == user_id:
        raise GuardViolation("you can't remove your own admin role")
    if not added and not removed:
        return sorted(current)

    now = utcnow()
    for role in added:
        db.add(UserRole(user_id=user_id, role=role, granted_by=actor.user_id, granted_at=now))
        db.add(_audit_row(actor, "grant_role", user_id, {"role": role}, now))
    if removed:
        stmt = select(UserRole).where(UserRole.user_id == user_id, col(UserRole.role).in_(removed))
        for row in (await db.exec(stmt)).all():
            await db.delete(row)
        for role in removed:
            db.add(_audit_row(actor, "revoke_role", user_id, {"role": role}, now))
    await db.commit()
    invalidate(*key)
    return sorted(wanted)


async def set_disabled(db: AsyncSession, actor: "AdminActor", user_id: uuid.UUID, disabled: bool) -> UserAccount:
    """Disable (ending their MCP grants) or re-enable a user; audited with the change."""
    account = await _get_account(db, user_id)
    if disabled and actor.user_id == user_id:
        raise GuardViolation("you can't disable yourself")
    if (account.disabled_at is not None) == disabled:
        return account

    now = utcnow()
    key = (account.issuer, account.provider_sub)
    if disabled:
        account.disabled_at, account.disabled_by = now, actor.user_id
        db.add(account)
        # Same transaction as the audit row: revocation is what cuts off MCP at once.
        revoked = await oauth_store.revoke_user_grants(db, account.provider_sub, commit=False)
        db.add(_audit_row(actor, "disable", user_id, {"revoked": revoked}, now))
    else:
        # Re-enabling doesn't restore MCP grants; the user connects again.
        account.disabled_at, account.disabled_by = None, None
        db.add(account)
        db.add(_audit_row(actor, "enable", user_id, {}, now))
    await db.commit()
    invalidate(*key)
    await db.refresh(account)
    return account


async def revoke_mcp(db: AsyncSession, actor: "AdminActor", user_id: uuid.UUID) -> int:
    """End all of a user's MCP grants without disabling them; returns how many."""
    account = await _get_account(db, user_id)
    now = utcnow()
    revoked = await oauth_store.revoke_user_grants(db, account.provider_sub, commit=False)
    db.add(_audit_row(actor, "revoke_mcp_grants", user_id, {"revoked": revoked}, now))
    await db.commit()
    return revoked


async def _get_account(db: AsyncSession, user_id: uuid.UUID) -> UserAccount:
    account = await db.get(UserAccount, user_id)
    if account is None:
        raise UserNotFound(str(user_id))
    return account


def _audit_row(actor: "AdminActor", action: str, target: uuid.UUID, detail: dict, at: datetime) -> UserAudit:
    return UserAudit(
        at=at, actor_user_id=actor.user_id, actor_label=actor.label,
        action=action, target_user_id=target, detail=detail,
    )


def _issuer(settings: Settings) -> str:
    issuer = settings.resolved_issuer
    if issuer is None:
        raise RuntimeError("resolving users needs an OIDC issuer; is auth configured?")
    return issuer


def _merge(provider_roles: list[str], app_roles: list[str]) -> tuple[list[str], dict[str, list[str]]]:
    sources: dict[str, set[str]] = {}
    for role in provider_roles:
        sources.setdefault(role, set()).add("provider")
    for role in app_roles:
        sources.setdefault(role, set()).add("app")
    return sorted(sources), {role: sorted(sources[role]) for role in sorted(sources)}


async def _find_account(db: AsyncSession, issuer: str, sub: str) -> UserAccount | None:
    stmt = select(UserAccount).where(UserAccount.issuer == issuer, UserAccount.provider_sub == sub)
    return (await db.exec(stmt)).first()


async def _app_roles(db: AsyncSession, user_id: uuid.UUID) -> list[str]:
    stmt = select(UserRole.role).where(UserRole.user_id == user_id).order_by(UserRole.role)
    return list((await db.exec(stmt)).all())


async def _insert_account(db: AsyncSession, account: UserAccount) -> UserAccount:
    """Insert a first-seen user; if a concurrent request won the race, return its row."""
    db.add(account)
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        existing = await _find_account(db, account.issuer, account.provider_sub)
        if existing is None:
            raise
        return existing
    return account


def _new_account(issuer: str, token_user: User) -> UserAccount:
    now = utcnow()
    return UserAccount(
        issuer=issuer,
        provider_sub=token_user.sub,
        name=token_user.name,
        email=token_user.email,
        provider_roles=sorted(set(token_user.roles)),
        provider_roles_seen_at=now,
        first_seen_at=now,
        last_seen_at=now,
    )


def _account_from_grant(issuer: str, grant: OAuthGrant) -> UserAccount:
    # Grants store "" for a missing name or email claim; the users table stores null.
    now = utcnow()
    return UserAccount(
        issuer=issuer,
        provider_sub=grant.user_sub,
        name=grant.user_name or None,
        email=grant.user_email or None,
        provider_roles=sorted(set(grant.roles)),
        provider_roles_seen_at=grant.created_at,
        first_seen_at=now,
        last_seen_at=now,
    )


async def _refresh_account(db: AsyncSession, account: UserAccount, token_user: User) -> bool:
    """Store the token's claims if they changed, or touch last_seen_at if it's gone stale.

    Returns whether it wrote the account.
    """
    now = utcnow()
    provider_roles = sorted(set(token_user.roles))
    changed = (account.name, account.email, account.provider_roles) != (
        token_user.name,
        token_user.email,
        provider_roles,
    )
    if not changed and now - account.last_seen_at < LAST_SEEN_REFRESH:
        return False
    account.name = token_user.name
    account.email = token_user.email
    account.provider_roles = provider_roles  # a new list: the JSON column isn't mutation-tracked
    account.provider_roles_seen_at = now
    account.last_seen_at = now
    db.add(account)
    await db.commit()
    return True
