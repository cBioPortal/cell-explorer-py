"""Resolving request identities against stored users: effective roles, throttling, cache."""

import asyncio
from datetime import datetime, timedelta

import pytest
import pytest_asyncio
from sqlmodel import SQLModel, select
from sqlmodel.ext.asyncio.session import AsyncSession

from cell_explorer_api.auth.models import User
from cell_explorer_api.config import Settings
from cell_explorer_api.db import create_engine
from cell_explorer_api.db.models import utcnow
from cell_explorer_api.db.oauth_models import OAuthGrant
from cell_explorer_api.db.user_models import UserAccount, UserRole
from cell_explorer_api.services import users
from cell_explorer_api.services.users import (
    AccountDisabled,
    invalidate,
    resolve_mcp_caller,
    resolve_person,
)

ISSUER = "https://auth.example.com/realms/r"
SETTINGS = Settings(keycloak_url="https://auth.example.com", keycloak_realm="r", user_cache_ttl_seconds=0)
PERSON = User(sub="s1", name="A", email="a@x", roles=["r1"])


@pytest.fixture(autouse=True)
def _empty_cache():
    users._cache.clear()
    yield
    users._cache.clear()


@pytest_asyncio.fixture
async def engine(tmp_path):
    # A file database, not :memory:, so concurrent sessions get their own
    # connections and really contend, as they would on Postgres.
    eng = create_engine(f"sqlite+aiosqlite:///{tmp_path / 'users.db'}")
    async with eng.begin() as conn:
        await conn.run_sync(SQLModel.metadata.create_all)
    yield eng
    await eng.dispose()


async def _rows(engine) -> list[UserAccount]:
    async with AsyncSession(engine) as db:
        return list((await db.exec(select(UserAccount))).all())


async def _grant_app_role(engine, user_id, role):
    async with AsyncSession(engine) as db:
        db.add(UserRole(user_id=user_id, role=role))
        await db.commit()


async def _set_account(engine, user_id, **fields):
    async with AsyncSession(engine) as db:
        row = await db.get(UserAccount, user_id)
        for key, value in fields.items():
            setattr(row, key, value)
        db.add(row)
        await db.commit()


def _grant(sub="s1", roles=("old",)) -> OAuthGrant:
    return OAuthGrant(
        user_sub=sub,
        user_email="g@x",
        user_name="Granted",
        roles=list(roles),
        client_id="cid",
        resource="https://mcp.example.org/mcp",
        expires_at=utcnow() + timedelta(days=1),
    )


async def test_first_sight_creates_row_with_provider_roles(engine):
    user = await resolve_person(engine, SETTINGS, PERSON)

    assert user.roles == ["r1"]
    assert user.role_sources == {"r1": ["provider"]}
    assert user.id is not None
    [row] = await _rows(engine)
    assert row.id == user.id
    assert row.issuer == ISSUER
    assert row.provider_sub == "s1"
    assert (row.name, row.email) == ("A", "a@x")
    assert row.provider_roles == ["r1"]
    assert row.provider_roles_seen_at is not None


async def test_app_grant_merged_and_sourced(engine):
    first = await resolve_person(engine, SETTINGS, PERSON)
    await _grant_app_role(engine, first.id, "admin")
    await _grant_app_role(engine, first.id, "r1")

    user = await resolve_person(engine, SETTINGS, PERSON)

    assert user.roles == ["admin", "r1"]
    assert user.role_sources == {"admin": ["app"], "r1": ["app", "provider"]}
    assert user.via_mcp is False


async def test_disabled_raises(engine):
    first = await resolve_person(engine, SETTINGS, PERSON)
    await _set_account(engine, first.id, disabled_at=utcnow())

    with pytest.raises(AccountDisabled):
        await resolve_person(engine, SETTINGS, PERSON)


async def test_missing_name_and_email_claims(engine):
    user = await resolve_person(engine, SETTINGS, User(sub="s2", roles=[]))

    assert user.roles == []
    assert user.role_sources == {}
    [row] = await _rows(engine)
    assert row.name is None
    assert row.email is None


async def test_last_seen_write_is_throttled(engine, monkeypatch):
    t0 = datetime(2026, 12, 11, 12, 0, 0)
    clock = {"now": t0}
    monkeypatch.setattr(users, "utcnow", lambda: clock["now"])

    await resolve_person(engine, SETTINGS, PERSON)
    clock["now"] = t0 + timedelta(minutes=5)
    await resolve_person(engine, SETTINGS, PERSON)
    [row] = await _rows(engine)
    assert row.last_seen_at == t0

    clock["now"] = t0 + timedelta(minutes=6)
    changed = PERSON.model_copy(update={"roles": ["r1", "r2"]})
    user = await resolve_person(engine, SETTINGS, changed)
    [row] = await _rows(engine)
    assert row.provider_roles == ["r1", "r2"]
    assert row.last_seen_at == t0 + timedelta(minutes=6)
    assert user.roles == ["r1", "r2"]

    # Identical claims still refresh last_seen_at once the throttle window passes.
    clock["now"] = t0 + timedelta(minutes=17)
    await resolve_person(engine, SETTINGS, changed)
    [row] = await _rows(engine)
    assert row.last_seen_at == t0 + timedelta(minutes=17)


async def test_concurrent_first_sight_makes_one_row(engine, monkeypatch):
    # Hold both callers after their initial lookup finds nothing, so both go
    # on to insert: one wins, the other hits the unique constraint and re-reads.
    barrier = asyncio.Barrier(2)
    misses = 0
    find = users._find_account

    async def find_then_meet(db, issuer, sub):
        nonlocal misses
        row = await find(db, issuer, sub)
        if row is None:
            misses += 1
            await barrier.wait()
        return row

    monkeypatch.setattr(users, "_find_account", find_then_meet)

    async with asyncio.timeout(10):
        a, b = await asyncio.gather(
            resolve_person(engine, SETTINGS, PERSON),
            resolve_person(engine, SETTINGS, PERSON),
        )

    assert misses == 2
    assert a.id == b.id
    assert len(await _rows(engine)) == 1


async def test_cache_hides_change_until_ttl(engine):
    cached = Settings(keycloak_url="https://auth.example.com", keycloak_realm="r", user_cache_ttl_seconds=60)
    first = await resolve_person(engine, cached, PERSON)
    await _grant_app_role(engine, first.id, "admin")

    assert "admin" not in (await resolve_person(engine, cached, PERSON)).roles

    invalidate(ISSUER, "s1")
    assert "admin" in (await resolve_person(engine, cached, PERSON)).roles


async def test_zero_ttl_ignores_cached_entry(engine):
    cached = Settings(keycloak_url="https://auth.example.com", keycloak_realm="r", user_cache_ttl_seconds=60)
    first = await resolve_person(engine, cached, PERSON)
    await _grant_app_role(engine, first.id, "admin")

    assert "admin" in (await resolve_person(engine, SETTINGS, PERSON)).roles


async def test_mcp_caller_uses_live_roles_not_snapshot(engine):
    first = await resolve_person(engine, SETTINGS, PERSON)
    await _grant_app_role(engine, first.id, "admin")

    user = await resolve_mcp_caller(engine, SETTINGS, _grant(roles=["old"]))

    assert user is not None
    assert user.roles == ["admin", "r1"]
    assert user.role_sources == {"admin": ["app"], "r1": ["provider"]}
    assert user.via_mcp is True
    assert user.id == first.id


async def test_mcp_caller_creates_missing_row_from_grant(engine):
    user = await resolve_mcp_caller(engine, SETTINGS, _grant(sub="new", roles=["g1"]))

    assert user is not None
    assert user.roles == ["g1"]
    [row] = await _rows(engine)
    assert (row.issuer, row.provider_sub) == (ISSUER, "new")
    assert (row.name, row.email) == ("Granted", "g@x")
    assert row.provider_roles == ["g1"]
    assert user.id == row.id


async def test_mcp_caller_disabled_is_none(engine):
    first = await resolve_person(engine, SETTINGS, PERSON)
    await _set_account(engine, first.id, disabled_at=utcnow())

    assert await resolve_mcp_caller(engine, SETTINGS, _grant()) is None


async def test_effective_user_merges_stored_roles_even_when_disabled(engine):
    first = await resolve_person(engine, SETTINGS, PERSON)
    await _grant_app_role(engine, first.id, "admin")
    await _set_account(engine, first.id, disabled_at=utcnow())

    async with AsyncSession(engine) as db:
        row = await db.get(UserAccount, first.id)
        user = await users.effective_user(db, row)

    assert user.id == first.id
    assert user.sub == "s1"
    assert user.roles == ["admin", "r1"]
    assert user.role_sources == {"admin": ["app"], "r1": ["provider"]}
