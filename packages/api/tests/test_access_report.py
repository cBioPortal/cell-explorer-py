"""The access report says whether a user can open each dataset, and why."""

import pytest_asyncio
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from cell_explorer_api.config import Settings
from cell_explorer_api.db.models import Dataset, Datasource, DatasourceType, utcnow
from cell_explorer_api.db.user_models import UserAccount, UserRole
from cell_explorer_api.services.access import user_can_access
from cell_explorer_api.services.access_report import build_access_report
from cell_explorer_api.services.users import effective_user

ISSUER = "https://auth.example.com/realms/r"
SETTINGS = Settings(keycloak_url="https://auth.example.com", keycloak_realm="r")


@pytest_asyncio.fixture
async def engine(tables_db_engine):
    async with AsyncSession(tables_db_engine) as db:
        src = Datasource(name="CDN", type=DatasourceType.HTTP_TOKEN, base_url="https://cdn.example.com")
        db.add(src)
        await db.flush()
        for slug, public, roles, mcp in (
            ("pub", True, [], False),
            ("priv-r", False, ["r"], True),
            ("priv-s", False, ["s"], False),
        ):
            db.add(Dataset(
                datasource_id=src.id, name=slug.upper(), slug=slug, path=f"{slug}.zarr",
                is_public=public, required_roles=roles, mcp_enabled=mcp,
            ))
        await db.commit()
    yield tables_db_engine
    await tables_db_engine.dispose()


async def _account(engine, sub, *, provider=(), app=(), disabled=False) -> UserAccount:
    async with AsyncSession(engine, expire_on_commit=False) as db:
        account = UserAccount(
            issuer=ISSUER, provider_sub=sub, provider_roles=list(provider),
            disabled_at=utcnow() if disabled else None,
        )
        db.add(account)
        await db.flush()
        for role in app:
            db.add(UserRole(user_id=account.id, role=role))
        await db.commit()
        return account


async def _report(engine, account, settings=SETTINGS) -> dict:
    async with AsyncSession(engine) as db:
        return await build_access_report(db, settings, account)


def _by_slug(report) -> dict[str, dict]:
    return {d["slug"]: d for d in report["datasets"]}


async def test_report_agrees_with_user_can_access(engine):
    accounts = [
        await _account(engine, "none"),
        await _account(engine, "prov", provider=["r"]),
        await _account(engine, "app", app=["r"]),
        await _account(engine, "admin", app=["admin"]),
        await _account(engine, "off", app=["r"], disabled=True),
    ]
    async with AsyncSession(engine) as db:
        datasets = {d.slug: d for d in (await db.exec(select(Dataset))).all()}
    checked = 0
    for account in accounts:
        report = await _report(engine, account)
        async with AsyncSession(engine) as db:
            user = None if account.disabled_at else await effective_user(db, account)
        assert report["user"]["status"] == ("disabled" if account.disabled_at else "active")
        assert set(_by_slug(report)) == set(datasets)
        for slug, ds in datasets.items():
            assert _by_slug(report)[slug]["allowed"] == user_can_access(ds, user=user), (account.provider_sub, slug)
            checked += 1
    assert checked == 15
    # The disabled user holds "r" but is shut out of everything private.
    off = _by_slug(await _report(engine, accounts[-1]))
    assert off["pub"] == {"slug": "pub", "name": "PUB", "allowed": True, "reason": "public"}
    assert off["priv-r"]["allowed"] is False
    assert off["priv-r"]["reason"] == "denied: user disabled"
    assert off["priv-s"]["reason"] == "denied: user disabled; not over MCP"


async def test_reason_names_role_source(engine):
    app = _by_slug(await _report(engine, await _account(engine, "app", app=["r"])))
    prov = _by_slug(await _report(engine, await _account(engine, "prov", provider=["r"])))
    both = _by_slug(await _report(engine, await _account(engine, "both", provider=["r"], app=["r"])))
    admin = _by_slug(await _report(engine, await _account(engine, "admin", provider=["admin"])))
    app_admin = _by_slug(await _report(engine, await _account(engine, "app-admin", app=["admin"])))
    assert app["priv-r"]["reason"] == "role r (app)"
    assert prov["priv-r"]["reason"] == "role r (provider)"
    assert both["priv-r"]["reason"] == "role r (provider+app)"
    assert admin["priv-r"]["reason"] == "admin (provider)"
    assert app_admin["priv-r"]["reason"] == "admin (app)"
    assert admin["priv-s"] == {
        "slug": "priv-s", "name": "PRIV-S", "allowed": True, "reason": "admin (provider); not over MCP",
    }


async def test_denied_lists_needed_roles(engine):
    report = _by_slug(await _report(engine, await _account(engine, "none")))
    assert report["priv-s"] == {
        "slug": "priv-s", "name": "PRIV-S", "allowed": False,
        "reason": "denied: needs one of [s]; not over MCP",
    }
    assert report["priv-r"]["reason"] == "denied: needs one of [r]"


async def test_chat_reason_follows_gate(engine):
    gated = SETTINGS.model_copy(update={"chat_required_role": "chat"})
    report = await _report(engine, await _account(engine, "none"), gated)
    assert report["chat"] == {"allowed": False, "reason": "missing_role:chat"}

    report = await _report(engine, await _account(engine, "chatter", app=["chat"]), gated)
    assert report["chat"] == {"allowed": True, "reason": None}

    report = await _report(engine, await _account(engine, "off", app=["chat"], disabled=True), gated)
    assert report["chat"] == {"allowed": False, "reason": "denied: user disabled"}


async def test_report_user_summary(engine):
    account = await _account(engine, "both", provider=["r"], app=["s"])
    user = (await _report(engine, account))["user"]
    assert user == {
        "id": account.id,
        "status": "active",
        "roles": ["r", "s"],
        "role_sources": {"r": ["provider"], "s": ["app"]},
        "provider_roles_seen_at": None,
    }
