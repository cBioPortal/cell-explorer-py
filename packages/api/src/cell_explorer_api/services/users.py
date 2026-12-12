"""Resolve request identities against stored users.

Effective roles are the provider's roles (from the token, or for MCP callers the
ones last stored) together with the roles granted inside Cell Explorer.
"""

import time
import uuid
from datetime import timedelta

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from cell_explorer_api.auth.models import User
from cell_explorer_api.config import Settings
from cell_explorer_api.db.models import utcnow
from cell_explorer_api.db.oauth_models import OAuthGrant
from cell_explorer_api.db.user_models import UserAccount, UserRole

# Unchanged claims refresh last_seen_at at most this often.
LAST_SEEN_REFRESH = timedelta(minutes=10)

# Per replica: (issuer, sub) -> (expires_monotonic, user_id, disabled, app_roles).
_cache: dict[tuple[str, str], tuple[float, uuid.UUID, bool, list[str]]] = {}


class AccountDisabled(Exception):
    """The person's account has been disabled by an admin."""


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
            if account is None:
                account = await _insert_account(db, _new_account(issuer, token_user))
            elif account.disabled_at is None:
                await _refresh_account(db, account, token_user)
            user_id, disabled = account.id, account.disabled_at is not None
            app_roles = await _app_roles(db, user_id)
        if settings.user_cache_ttl_seconds > 0:
            expires = time.monotonic() + settings.user_cache_ttl_seconds
            _cache[key] = (expires, user_id, disabled, app_roles)
    if disabled:
        raise AccountDisabled(token_user.sub)
    roles, role_sources = _merge(token_user.roles, app_roles)
    return token_user.model_copy(update={"id": user_id, "roles": roles, "role_sources": role_sources})


async def resolve_mcp_caller(engine: AsyncEngine, settings: Settings, grant: OAuthGrant) -> User | None:
    """The grant's user with live effective roles (not the grant's snapshot); None if disabled."""
    issuer = _issuer(settings)
    async with AsyncSession(engine, expire_on_commit=False) as db:
        account = await _find_account(db, issuer, grant.user_sub)
        if account is None:
            account = await _insert_account(db, _account_from_grant(issuer, grant))
        if account.disabled_at is not None:
            return None
        user = await effective_user(db, account)
    return user.model_copy(update={"via_mcp": True})


async def effective_user(db: AsyncSession, app_user: UserAccount) -> User:
    """A stored user with provider roles from the row merged with app grants, disabled or not."""
    roles, role_sources = _merge(app_user.provider_roles, await _app_roles(db, app_user.id))
    return User(
        sub=app_user.provider_sub,
        name=app_user.name,
        email=app_user.email,
        roles=roles,
        role_sources=role_sources,
        id=app_user.id,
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


async def _refresh_account(db: AsyncSession, account: UserAccount, token_user: User) -> None:
    """Store the token's claims if they changed, or touch last_seen_at if it's gone stale."""
    now = utcnow()
    provider_roles = sorted(set(token_user.roles))
    changed = (account.name, account.email, account.provider_roles) != (
        token_user.name,
        token_user.email,
        provider_roles,
    )
    if not changed and now - account.last_seen_at < LAST_SEEN_REFRESH:
        return
    account.name = token_user.name
    account.email = token_user.email
    account.provider_roles = provider_roles  # a new list: the JSON column isn't mutation-tracked
    account.provider_roles_seen_at = now
    account.last_seen_at = now
    db.add(account)
    await db.commit()
