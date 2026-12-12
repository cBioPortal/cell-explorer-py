"""Admins grant app roles, disable users and revoke MCP access; every change is audited."""

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import StaticPool
from sqlmodel import SQLModel, select
from sqlmodel.ext.asyncio.session import AsyncSession

from cell_explorer_api.auth.models import User
from cell_explorer_api.config import Settings
from cell_explorer_api.db.models import Collection, Dataset, Datasource, DatasourceType
from cell_explorer_api.db.oauth_models import OAuthGrant
from cell_explorer_api.db.user_models import UserAccount, UserAudit, UserRole
from cell_explorer_api.main import create_app
from cell_explorer_api.services import oauth_store as store

BASE = "https://ce.test"
RES = "https://mcp.test/mcp"
ADMIN_KEY = "admin-key"
KEY = {"Authorization": f"Bearer {ADMIN_KEY}"}
ISSUER = "https://auth.example.com/realms/test-realm"
ADMIN = User(sub="admin1", email="admin@example.org", name="Admin", roles=[])
TARGET = User(sub="u1", email="u@example.org", name="U", roles=[])


@pytest_asyncio.fixture
async def engine():
    eng = create_async_engine("sqlite+aiosqlite://", poolclass=StaticPool)
    try:
        async with eng.begin() as conn:
            await conn.run_sync(SQLModel.metadata.create_all)
        yield eng
    finally:
        await eng.dispose()


@pytest_asyncio.fixture
async def world(engine, monkeypatch):
    monkeypatch.setattr(
        "cell_explorer_api.routes.datasets.mint_credentials",
        lambda ds, path: {"credential_type": "token", "url": "https://cdn.example.com/x", "token": "t"},
    )
    async with AsyncSession(engine) as db:
        src = Datasource(
            name="CDN", type=DatasourceType.HTTP_TOKEN,
            base_url="https://cdn.example.com", credential_ref="TEST_CDN",
        )
        db.add(src)
        await db.flush()
        col = Collection(name="Study", slug="study")
        db.add(col)
        await db.flush()
        db.add(Dataset(
            datasource_id=src.id, collection_id=col.id, name="pub", slug="pub",
            path="pub.zarr", is_public=True,
        ))
        db.add(Dataset(
            datasource_id=src.id, collection_id=col.id, name="priv-a", slug="priv-a",
            path="a.zarr", is_public=False, required_roles=["a"], mcp_enabled=True,
        ))
        db.add(Dataset(
            datasource_id=src.id, collection_id=col.id, name="priv-b", slug="priv-b",
            path="b.zarr", is_public=False, required_roles=["b"], mcp_enabled=True,
        ))
        await db.commit()


@pytest_asyncio.fixture
async def app(engine, world):
    # A long cache TTL: changes must take effect through invalidation or grant
    # revocation, never by the cache running out.
    app = create_app(Settings(
        database_url="sqlite+aiosqlite://",
        admin_api_key=ADMIN_KEY,
        keycloak_url="https://auth.example.com",
        keycloak_realm="test-realm",
        keycloak_client_id="test-client",
        keycloak_client_secret="test-secret",
        public_url=BASE,
        chat_required_role="chat",
        user_cache_ttl_seconds=60,
    ))
    await app.state.db_engine.dispose()
    app.state.db_engine = engine
    return app


@pytest.fixture
def token_user(monkeypatch):
    """The user any cookie decodes to; tests replace it via the returned dict."""
    current = {"user": ADMIN}
    monkeypatch.setattr(
        "cell_explorer_api.auth.oidc.OidcClient.decode_token",
        lambda self, token: current["user"],
    )
    return current


@pytest_asyncio.fixture
async def client(app, token_user):
    async with AsyncClient(transport=ASGITransport(app=app), base_url=BASE) as c:
        yield c


@pytest_asyncio.fixture
async def signed_in(app, token_user):
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url=BASE, cookies={"cce_access": "tok"},
    ) as c:
        yield c


async def _account(engine, person: User, *, roles=()) -> UserAccount:
    async with AsyncSession(engine, expire_on_commit=False) as db:
        account = UserAccount(
            issuer=ISSUER, provider_sub=person.sub, name=person.name, email=person.email,
            provider_roles=list(person.roles),
        )
        db.add(account)
        await db.flush()
        for role in roles:
            db.add(UserRole(user_id=account.id, role=role))
        await db.commit()
        return account


async def _admin(engine) -> UserAccount:
    """The signed-in admin, an admin through an app grant."""
    return await _account(engine, ADMIN, roles=["admin"])


async def _app_roles(engine, account) -> list[str]:
    async with AsyncSession(engine) as db:
        stmt = select(UserRole.role).where(UserRole.user_id == account.id).order_by(UserRole.role)
        return list((await db.exec(stmt)).all())


async def _audit(engine, account) -> list[UserAudit]:
    async with AsyncSession(engine) as db:
        stmt = select(UserAudit).where(UserAudit.target_user_id == account.id).order_by(UserAudit.at)
        return list((await db.exec(stmt)).all())


async def _api_token(engine, person: User) -> str:
    async with AsyncSession(engine) as db:
        grant = await store.create_grant(db, user=person, client_id="c1", resource=RES)
        token, _ = await store.issue_token(db, grant=grant, kind="api", audience="api")
        return token


async def _slugs(client, headers=None):
    resp = await client.get("/api/datasets", headers=headers)
    assert resp.status_code == 200
    return sorted(d["slug"] for d in resp.json()["datasets"])


async def test_grantable_roles_lists_used_roles(client):
    resp = await client.get("/api/admin/roles/grantable", headers=KEY)
    assert resp.status_code == 200
    assert resp.json() == {"roles": ["a", "admin", "b", "chat"]}


async def test_routes_need_admin(engine, client, signed_in):
    target = await _account(engine, TARGET)
    assert (await client.get("/api/admin/roles/grantable")).status_code == 403
    assert (await signed_in.put(f"/api/admin/users/{target.id}/roles", json={"roles": ["a"]})).status_code == 403
    assert (await signed_in.post(f"/api/admin/users/{target.id}/disable")).status_code == 403
    assert await _app_roles(engine, target) == []


async def test_grant_and_revoke_are_audited(engine, signed_in):
    admin = await _admin(engine)
    target = await _account(engine, TARGET)
    url = f"/api/admin/users/{target.id}/roles"

    resp = await signed_in.put(url, json={"roles": ["a"]})
    assert resp.status_code == 200
    assert resp.json() == {"roles": ["a"]}
    assert await _app_roles(engine, target) == ["a"]

    resp = await signed_in.put(url, json={"roles": []})
    assert resp.status_code == 200
    assert resp.json() == {"roles": []}
    assert await _app_roles(engine, target) == []

    rows = await _audit(engine, target)
    assert [(r.action, r.detail) for r in rows] == [
        ("grant_role", {"role": "a"}),
        ("revoke_role", {"role": "a"}),
    ]
    assert all(r.actor_user_id == admin.id and r.actor_label == ADMIN.email for r in rows)


async def test_unchanged_roles_add_no_audit_rows(engine, client):
    target = await _account(engine, TARGET, roles=["a"])
    resp = await client.put(f"/api/admin/users/{target.id}/roles", json={"roles": ["a", "a"]}, headers=KEY)
    assert resp.status_code == 200
    assert resp.json() == {"roles": ["a"]}
    assert await _audit(engine, target) == []


async def test_grant_applies_at_once_despite_cache(engine, client, signed_in, token_user):
    """The target's cached resolution is dropped, so a 60 s TTL doesn't delay the grant."""
    target = await _account(engine, TARGET)
    token_user["user"] = TARGET
    assert await _slugs(signed_in) == ["pub"]  # now cached without "a"
    resp = await client.put(f"/api/admin/users/{target.id}/roles", json={"roles": ["a"]}, headers=KEY)
    assert resp.status_code == 200
    assert await _slugs(signed_in) == ["priv-a", "pub"]


async def test_unknown_role_rejected(engine, client):
    target = await _account(engine, TARGET)
    resp = await client.put(f"/api/admin/users/{target.id}/roles", json={"roles": ["nope"]}, headers=KEY)
    assert resp.status_code == 422
    assert await _app_roles(engine, target) == []
    assert await _audit(engine, target) == []


async def test_kept_role_no_longer_grantable_is_ok(engine, client):
    target = await _account(engine, TARGET, roles=["gone"])
    resp = await client.put(f"/api/admin/users/{target.id}/roles", json={"roles": ["gone", "a"]}, headers=KEY)
    assert resp.status_code == 200
    assert resp.json() == {"roles": ["a", "gone"]}
    assert await _app_roles(engine, target) == ["a", "gone"]
    assert [(r.action, r.detail) for r in await _audit(engine, target)] == [("grant_role", {"role": "a"})]


async def test_cannot_remove_own_admin(engine, client, signed_in):
    admin = await _admin(engine)
    url = f"/api/admin/users/{admin.id}/roles"
    assert (await signed_in.put(url, json={"roles": []})).status_code == 422
    assert await _app_roles(engine, admin) == ["admin"]
    assert await _audit(engine, admin) == []

    resp = await client.put(url, json={"roles": []}, headers=KEY)
    assert resp.status_code == 200
    assert await _app_roles(engine, admin) == []


async def test_cookie_admin_may_change_own_other_roles(engine, signed_in):
    admin = await _admin(engine)
    resp = await signed_in.put(f"/api/admin/users/{admin.id}/roles", json={"roles": ["admin", "a"]})
    assert resp.status_code == 200
    assert resp.json() == {"roles": ["a", "admin"]}


async def test_cannot_disable_self(engine, signed_in):
    admin = await _admin(engine)
    assert (await signed_in.post(f"/api/admin/users/{admin.id}/disable")).status_code == 422
    async with AsyncSession(engine) as db:
        assert (await db.get(UserAccount, admin.id)).disabled_at is None
    assert await _audit(engine, admin) == []


async def test_disable_and_enable_are_audited(engine, signed_in):
    admin = await _admin(engine)
    target = await _account(engine, TARGET)

    resp = await signed_in.post(f"/api/admin/users/{target.id}/disable")
    assert resp.status_code == 200
    body = resp.json()
    assert body["id"] == str(target.id)
    assert body["disabled_at"] is not None
    async with AsyncSession(engine) as db:
        row = await db.get(UserAccount, target.id)
        assert row.disabled_at is not None
        assert row.disabled_by == admin.id

    resp = await signed_in.post(f"/api/admin/users/{target.id}/enable")
    assert resp.status_code == 200
    assert resp.json() == {"id": str(target.id), "disabled_at": None}
    async with AsyncSession(engine) as db:
        row = await db.get(UserAccount, target.id)
        assert row.disabled_at is None
        assert row.disabled_by is None

    assert [(r.action, r.detail) for r in await _audit(engine, target)] == [
        ("disable", {"revoked": 0}),
        ("enable", {}),
    ]


async def test_disable_shuts_out_cached_cookie_session(engine, client, signed_in, token_user):
    target = await _account(engine, TARGET, roles=["a"])
    token_user["user"] = TARGET
    assert await _slugs(signed_in) == ["priv-a", "pub"]  # now cached as enabled
    assert (await client.post(f"/api/admin/users/{target.id}/disable", headers=KEY)).status_code == 200
    assert await _slugs(signed_in) == ["pub"]


async def test_disable_revokes_mcp_now(engine, client):
    target = await _account(engine, TARGET, roles=["a"])
    h = {"Authorization": f"Bearer {await _api_token(engine, TARGET)}"}
    assert await _slugs(client, h) == ["priv-a", "pub"]

    assert (await client.post(f"/api/admin/users/{target.id}/disable", headers=KEY)).status_code == 200

    assert await _slugs(client, h) == ["pub"]
    assert (await client.post("/api/datasets/priv-a/access", headers=h)).status_code == 401
    async with AsyncSession(engine) as db:
        grants = (await db.exec(select(OAuthGrant).where(OAuthGrant.user_sub == TARGET.sub))).all()
        assert grants and all(g.revoked_at is not None for g in grants)
    assert [(r.action, r.detail) for r in await _audit(engine, target)] == [("disable", {"revoked": 1})]


async def test_enable_does_not_restore_mcp(engine, client):
    target = await _account(engine, TARGET, roles=["a"])
    h = {"Authorization": f"Bearer {await _api_token(engine, TARGET)}"}
    assert (await client.post(f"/api/admin/users/{target.id}/disable", headers=KEY)).status_code == 200
    assert (await client.post(f"/api/admin/users/{target.id}/enable", headers=KEY)).status_code == 200
    assert await _slugs(client, h) == ["pub"]
    assert (await client.post("/api/datasets/priv-a/access", headers=h)).status_code == 401


async def test_admin_api_key_actions_are_audited_as_key(engine, client):
    target = await _account(engine, TARGET)
    assert (await client.put(f"/api/admin/users/{target.id}/roles", json={"roles": ["a"]}, headers=KEY)).status_code == 200
    assert (await client.post(f"/api/admin/users/{target.id}/disable", headers=KEY)).status_code == 200
    assert (await client.post(f"/api/admin/users/{target.id}/revoke-mcp", headers=KEY)).status_code == 200
    rows = await _audit(engine, target)
    assert [r.action for r in rows] == ["grant_role", "disable", "revoke_mcp_grants"]
    assert all(r.actor_user_id is None and r.actor_label == "ADMIN_API_KEY" for r in rows)
    async with AsyncSession(engine) as db:
        assert (await db.get(UserRole, (await _role_row(engine, target, "a")).id)).granted_by is None
        assert (await db.get(UserAccount, target.id)).disabled_by is None


async def _role_row(engine, account, role) -> UserRole:
    async with AsyncSession(engine) as db:
        stmt = select(UserRole).where(UserRole.user_id == account.id, UserRole.role == role)
        return (await db.exec(stmt)).one()


async def test_revoke_mcp_without_disabling(engine, client):
    target = await _account(engine, TARGET, roles=["a"])
    h = {"Authorization": f"Bearer {await _api_token(engine, TARGET)}"}
    resp = await client.post(f"/api/admin/users/{target.id}/revoke-mcp", headers=KEY)
    assert resp.status_code == 200
    assert resp.json() == {"revoked": 1}
    assert await _slugs(client, h) == ["pub"]
    async with AsyncSession(engine) as db:
        assert (await db.get(UserAccount, target.id)).disabled_at is None
    assert [(r.action, r.detail) for r in await _audit(engine, target)] == [("revoke_mcp_grants", {"revoked": 1})]


async def test_unknown_user_is_404(client):
    missing = "00000000-0000-0000-0000-000000000000"
    assert (await client.put(f"/api/admin/users/{missing}/roles", json={"roles": []}, headers=KEY)).status_code == 404
    for action in ("disable", "enable", "revoke-mcp"):
        assert (await client.post(f"/api/admin/users/{missing}/{action}", headers=KEY)).status_code == 404, action
