"""The role catalog service and automatic registration."""

import uuid
from datetime import datetime, timedelta

import pytest
import pytest_asyncio
from sqlalchemy.exc import IntegrityError
from sqlmodel import SQLModel, select
from sqlmodel.ext.asyncio.session import AsyncSession

from cell_explorer_api.auth.admin import AdminActor
from cell_explorer_api.auth.models import User
from cell_explorer_api.config import Settings
from cell_explorer_api.db import create_engine
from cell_explorer_api.db.models import Dataset, Datasource, DatasourceType, utcnow
from cell_explorer_api.db.oauth_models import OAuthGrant
from cell_explorer_api.db.user_models import Role, UserAccount, UserRole
from cell_explorer_api.services import roles, users
from cell_explorer_api.services.roles import (
    InvalidRole,
    RoleExists,
    RoleInUse,
    RoleNotFound,
    create_role,
    delete_role,
    list_roles,
    register_roles,
    sync_roles,
)

SETTINGS = Settings(
    keycloak_url="https://auth.example.com", keycloak_realm="r",
    user_cache_ttl_seconds=0, chat_required_role="chat",
)
ACTOR = AdminActor(user_id=uuid.uuid4(), label="tester")


@pytest.fixture(autouse=True)
def _empty_cache():
    users._cache.clear()
    yield
    users._cache.clear()


@pytest_asyncio.fixture
async def engine(tmp_path):
    eng = create_engine(f"sqlite+aiosqlite:///{tmp_path / 'roles.db'}")
    async with eng.begin() as conn:
        await conn.run_sync(SQLModel.metadata.create_all)
    yield eng
    await eng.dispose()


@pytest_asyncio.fixture
async def db(engine):
    async with AsyncSession(engine, expire_on_commit=False) as session:
        yield session


async def _names(engine) -> dict[str, Role]:
    async with AsyncSession(engine) as s:
        return {r.name: r for r in (await s.exec(select(Role))).all()}


async def _add_datasets(db, **required):
    source = Datasource(name="s", type=DatasourceType.HTTP_TOKEN, base_url="https://x")
    db.add(source)
    await db.commit()
    for slug, req in required.items():
        db.add(Dataset(datasource_id=source.id, name=slug, slug=slug, path=slug, required_roles=req))
    await db.commit()


async def _add_user(db, sub, provider=(), app=()):
    account = UserAccount(issuer="i", provider_sub=sub, provider_roles=list(provider))
    db.add(account)
    await db.commit()
    for r in app:
        db.add(UserRole(user_id=account.id, role=r))
    await db.commit()
    return account


async def test_register_roles_inserts_missing_and_marks_provider(engine, db):
    await register_roles(db, ["a"])
    first = (await _names(engine))["a"]
    assert first.provider_seen_at is None
    await register_roles(db, ["a", "b"], from_provider=True)
    rows = await _names(engine)
    assert rows["a"].provider_seen_at is not None and rows["b"].provider_seen_at is not None
    stamp = rows["a"].provider_seen_at
    await register_roles(db, ["a"], from_provider=True)
    assert (await _names(engine))["a"].provider_seen_at == stamp


async def test_register_roles_tolerates_existing_rows(engine, db, monkeypatch):
    real = roles._register
    calls = []

    async def racing(session, names, from_provider):
        calls.append(1)
        if len(calls) == 1:
            # Another request inserts the row after our select, before our insert.
            async with AsyncSession(engine) as other:
                other.add(Role(name="a"))
                await other.commit()
            session.add(Role(name="a"))
            await session.commit()  # raises IntegrityError
        await real(session, names, from_provider)

    monkeypatch.setattr(roles, "_register", racing)
    await register_roles(db, ["a"], from_provider=True)

    assert len(calls) == 2
    rows = await _names(engine)
    assert list(rows) == ["a"] and rows["a"].provider_seen_at is not None


async def test_register_roles_swallows_other_errors(db, monkeypatch):
    async def boom(*a):
        raise RuntimeError("db down")

    monkeypatch.setattr(roles, "_register", boom)
    await register_roles(db, ["a"])  # no exception


async def test_sync_roles_registers_dataset_and_builtin_roles(engine, db):
    await _add_datasets(db, d=["ds-x"])
    await sync_roles(db, SETTINGS)
    assert {"admin", "chat", "ds-x"} <= set(await _names(engine))


async def test_list_roles_counts_users_and_datasets(db):
    await _add_user(db, "p", provider=["r"])
    await _add_user(db, "a", app=["r"])
    await _add_user(db, "b", provider=["r"], app=["r"])
    await register_roles(db, ["r"], from_provider=True)
    await _add_datasets(db, d2=["r"], d1=["r"])
    await create_role(db, ACTOR, "mine", None)

    by_name = {r.name: r for r in await list_roles(db, SETTINGS)}

    assert [r.name for r in await list_roles(db, SETTINGS)] == sorted(by_name)
    assert by_name["r"].user_count == 3
    assert by_name["r"].datasets == ["d1", "d2"]
    assert by_name["r"].sources == ["provider"]
    assert by_name["mine"].sources == ["app"]
    assert by_name["mine"].user_count == 0
    assert by_name["mine"].delete_blocked_reason is None
    assert by_name["chat"].is_chat_role


async def test_create_role_validates_name_and_conflicts(db):
    with pytest.raises(InvalidRole):
        await create_role(db, ACTOR, "lab crc", None)
    with pytest.raises(InvalidRole):
        await create_role(db, ACTOR, "x" * 101, None)
    role = await create_role(db, ACTOR, "lab-crc", "  ")
    assert role.created_by == ACTOR.user_id
    assert role.description is None
    with pytest.raises(RoleExists):
        await create_role(db, ACTOR, "lab-crc", None)
    with pytest.raises(InvalidRole):
        await create_role(db, ACTOR, "other", "x" * 501)
    assert (await roles.update_role(db, "lab-crc", " hi ")).description == "hi"
    with pytest.raises(RoleNotFound):
        await roles.update_role(db, "nope", "x")


async def test_delete_role_refusals_in_order(db):
    await sync_roles(db, SETTINGS)
    for name in ("held", "ds", "free"):
        await create_role(db, ACTOR, name, None)
    await _add_user(db, "u1", app=["held"])
    await _add_user(db, "u2", provider=["held"])
    await _add_datasets(db, d1=["ds"])

    expected = {
        "admin": "admin can't be deleted",
        "chat": "used as the chat role",
        "held": "held by 2 user(s)",
        "ds": "allowed by 1 dataset(s): d1",
    }
    for name, reason in expected.items():
        with pytest.raises(RoleInUse) as exc:
            await delete_role(db, SETTINGS, name)
        assert exc.value.reason == reason
    await delete_role(db, SETTINGS, "free")
    assert await db.get(Role, "free") is None
    with pytest.raises(RoleNotFound):
        await delete_role(db, SETTINGS, "free")


async def test_sign_in_registers_provider_roles(engine):
    person = User(sub="s1", name="A", email="a@x", roles=["kc-x"])
    await users.resolve_person(engine, SETTINGS, person)
    assert (await _names(engine))["kc-x"].provider_seen_at is not None

    await users.resolve_person(engine, SETTINGS, person.model_copy(update={"roles": ["kc-y"]}))
    assert (await _names(engine))["kc-y"].provider_seen_at is not None


async def test_mcp_account_creation_registers_roles(engine):
    grant = OAuthGrant(
        user_sub="s9", user_email="g@x", user_name="G", roles=["g"], client_id="c",
        resource="https://mcp.example.org/mcp", expires_at=utcnow() + timedelta(days=1),
    )
    await users.resolve_mcp_caller(engine, SETTINGS, grant)
    assert (await _names(engine))["g"].provider_seen_at is not None


async def test_grantable_roles_is_the_table(db):
    await create_role(db, ACTOR, "lonely", None)
    account = await _add_user(db, "u")
    assert "lonely" in await users.grantable_roles(db, SETTINGS)
    assert await users.set_app_roles(db, ACTOR, account.id, ["lonely"], SETTINGS) == ["lonely"]


async def test_effective_user_sub_falls_back_for_services(db):
    account = UserAccount(kind="service", name="bot")
    db.add(account)
    await db.commit()
    user = await users.effective_user(db, account)
    assert user.sub == f"service:{account.id}"


async def test_create_and_update_return_readable_roles_on_expiring_session(engine):
    # The app's sessions expire attributes on commit; the returned role must still be readable.
    async with AsyncSession(engine) as db:
        role = await create_role(db, ACTOR, "fresh", "d")
        assert (role.name, role.description) == ("fresh", "d")
        role = await roles.update_role(db, "fresh", "e")
        assert (role.name, role.description) == ("fresh", "e")


async def test_register_roles_updates_provider_last_seen(db, monkeypatch):
    t1 = utcnow()
    t2 = t1 + timedelta(hours=1)
    monkeypatch.setattr(roles, "utcnow", lambda: t1)
    await register_roles(db, ["a"], from_provider=True)
    monkeypatch.setattr(roles, "utcnow", lambda: t2)
    await register_roles(db, ["a"], from_provider=True)
    role = await db.get(Role, "a")
    await db.refresh(role)
    assert role.provider_seen_at == t1
    assert role.provider_last_seen_at == t2
    assert role.created_in_app is False


async def test_sources_dual_and_defaults(db):
    await create_role(db, ACTOR, "both", None)
    await register_roles(db, ["both", "prov"], from_provider=True)
    await create_role(db, ACTOR, "mine", None)
    await _add_datasets(db, d=["ds-only"])
    by_name = {r.name: r for r in await list_roles(db, SETTINGS)}
    assert by_name["both"].sources == ["provider", "app"]
    assert by_name["prov"].sources == ["provider"]
    assert by_name["mine"].sources == ["app"]
    assert by_name["ds-only"].sources == ["app"]
    assert by_name["prov"].provider_last_seen_at is not None
    assert by_name["mine"].provider_last_seen_at is None


async def test_sign_in_touch_advances_provider_last_seen(engine, monkeypatch):
    t0 = datetime(2026, 12, 11, 12, 0, 0)
    clock = {"now": t0}
    monkeypatch.setattr(users, "utcnow", lambda: clock["now"])
    monkeypatch.setattr(roles, "utcnow", lambda: clock["now"])
    person = User(sub="s1", name="P", email="p@x.org", roles=["kc"])

    async def last_seen():
        async with AsyncSession(engine) as s:
            return (await s.get(Role, "kc")).provider_last_seen_at

    await users.resolve_person(engine, SETTINGS, person)
    assert await last_seen() == t0
    clock["now"] = t0 + timedelta(minutes=5)
    await users.resolve_person(engine, SETTINGS, person)
    assert await last_seen() == t0
    clock["now"] = t0 + timedelta(minutes=11)
    await users.resolve_person(engine, SETTINGS, person)
    assert await last_seen() == t0 + timedelta(minutes=11)
