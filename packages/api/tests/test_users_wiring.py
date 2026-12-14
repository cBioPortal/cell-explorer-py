"""Every auth path resolves the caller against the users table: app grants apply, disabled users are shut out."""

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import StaticPool
from sqlmodel import SQLModel, select
from sqlmodel.ext.asyncio.session import AsyncSession

from cell_explorer_api.auth.models import User
from cell_explorer_api.config import Settings
from cell_explorer_api.db.models import Collection, Datasource, DatasourceType, utcnow
from cell_explorer_api.db.user_models import UserAccount, UserRole
from cell_explorer_api.main import create_app
from cell_explorer_api.services import oauth_store as store
from factories import make_dataset

BASE = "https://ce.test"
RES = "https://mcp.test/mcp"
ADMIN_KEY = "admin-key"
ISSUER = "https://auth.example.com/realms/test-realm"
PERSON = User(sub="u1", email="u@example.org", name="U", roles=[])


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
        await make_dataset(
            db, datasource=src, collection_id=col.id, name="pub", slug="pub",
            path="pub.zarr", is_public=True,
        )
        await make_dataset(
            db, datasource=src, collection_id=col.id, name="priv", slug="priv",
            path="priv.zarr", is_public=False, required_roles=["r"], mcp_enabled=True,
        )
        await db.commit()


@pytest_asyncio.fixture
async def app(engine, world):
    app = create_app(Settings(
        database_url="sqlite+aiosqlite://",
        admin_api_key=ADMIN_KEY,
        keycloak_url="https://auth.example.com",
        keycloak_realm="test-realm",
        keycloak_client_id="test-client",
        keycloak_client_secret="test-secret",
        public_url=BASE,
        user_cache_ttl_seconds=0,
    ))
    await app.state.db_engine.dispose()
    app.state.db_engine = engine
    return app


@pytest.fixture
def token_user(monkeypatch):
    """The user any cookie decodes to; tests replace it via the returned dict."""
    current = {"user": PERSON}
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


async def _account(engine, sub="u1", *, roles=(), disabled=False) -> UserAccount:
    async with AsyncSession(engine, expire_on_commit=False) as db:
        account = UserAccount(
            issuer=ISSUER, provider_sub=sub, name="U", email="u@example.org",
            disabled_at=utcnow() if disabled else None,
        )
        db.add(account)
        await db.flush()
        for role in roles:
            db.add(UserRole(user_id=account.id, role=role))
        await db.commit()
        return account


async def _slugs(client, headers=None):
    resp = await client.get("/api/datasets", headers=headers)
    assert resp.status_code == 200
    return sorted(d["slug"] for d in resp.json()["datasets"])


async def test_app_grant_opens_private_dataset(engine, signed_in):
    assert (await signed_in.post("/api/datasets/priv/access")).status_code == 403
    account = (await _account_lookup(engine))
    async with AsyncSession(engine) as db:
        db.add(UserRole(user_id=account.id, role="r"))
        await db.commit()
    assert (await signed_in.post("/api/datasets/priv/access")).status_code == 200
    assert await _slugs(signed_in) == ["priv", "pub"]


async def _account_lookup(engine, sub="u1") -> UserAccount:
    async with AsyncSession(engine) as db:
        return (await db.exec(select(UserAccount).where(UserAccount.provider_sub == sub))).one()


async def test_me_returns_effective_roles_and_sources(engine, signed_in, token_user):
    token_user["user"] = PERSON.model_copy(update={"roles": ["p"]})
    account = await _account(engine, roles=["r"])
    resp = await signed_in.get("/api/auth/me")
    assert resp.status_code == 200
    body = resp.json()
    assert body["roles"] == ["p", "r"]
    assert body["role_sources"] == {"p": ["provider"], "r": ["app"]}
    assert body["id"] == str(account.id)


async def test_me_is_403_account_disabled(engine, signed_in):
    await _account(engine, disabled=True)
    resp = await signed_in.get("/api/auth/me")
    assert resp.status_code == 403
    assert resp.json()["detail"] == "account_disabled"


async def test_token_exchange_returns_effective_roles(engine, client, token_user):
    token_user["user"] = PERSON.model_copy(update={"roles": ["p"]})
    account = await _account(engine, roles=["r"])
    resp = await client.post("/api/auth/token-exchange", json={"accessToken": "tok"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["roles"] == ["p", "r"]
    assert body["role_sources"] == {"p": ["provider"], "r": ["app"]}
    assert body["id"] == str(account.id)
    assert "cce_access" in resp.cookies


async def test_token_exchange_refuses_disabled_user(engine, client):
    await _account(engine, disabled=True)
    resp = await client.post("/api/auth/token-exchange", json={"accessToken": "tok"})
    assert resp.status_code == 403
    assert resp.json()["detail"] == "account_disabled"
    assert "set-cookie" not in resp.headers


async def test_disabled_user_is_anonymous_on_optional_routes(engine, signed_in, token_user):
    token_user["user"] = PERSON.model_copy(update={"roles": ["r"]})
    assert await _slugs(signed_in) == ["priv", "pub"]
    account = await _account_lookup(engine)
    async with AsyncSession(engine) as db:
        row = await db.get(UserAccount, account.id)
        row.disabled_at = utcnow()
        db.add(row)
        await db.commit()
    assert await _slugs(signed_in) == ["pub"]
    assert (await signed_in.post("/api/datasets/priv/access")).status_code == 401


async def test_app_granted_admin_passes_require_admin(engine, signed_in):
    assert (await signed_in.get("/api/admin/datasets")).status_code == 403
    account = await _account_lookup(engine)
    async with AsyncSession(engine) as db:
        db.add(UserRole(user_id=account.id, role="admin"))
        await db.commit()
    assert (await signed_in.get("/api/admin/datasets")).status_code == 200


async def test_disabled_admin_is_refused_by_require_admin(engine, signed_in, token_user):
    token_user["user"] = PERSON.model_copy(update={"roles": ["admin"]})
    await _account(engine, disabled=True)
    assert (await signed_in.get("/api/admin/datasets")).status_code == 403


async def test_admin_api_key_still_works(client):
    resp = await client.get("/api/admin/datasets", headers={"Authorization": f"Bearer {ADMIN_KEY}"})
    assert resp.status_code == 200


async def _api_token(engine, roles=()) -> str:
    async with AsyncSession(engine) as db:
        user = User(sub="u1", email="u@example.org", name="U", roles=list(roles))
        grant = await store.create_grant(db, user=user, client_id="c1", resource=RES)
        token, _ = await store.issue_token(db, grant=grant, kind="api", audience="api")
        return token


async def test_bearer_uses_live_roles(engine, client):
    token = await _api_token(engine, roles=[])
    h = {"Authorization": f"Bearer {token}"}
    assert (await client.post("/api/datasets/priv/access", headers=h)).status_code == 404
    account = await _account_lookup(engine)
    async with AsyncSession(engine) as db:
        db.add(UserRole(user_id=account.id, role="r"))
        await db.commit()
    assert (await client.post("/api/datasets/priv/access", headers=h)).status_code == 200
    assert await _slugs(client, h) == ["priv", "pub"]


async def test_bearer_disabled_user_is_anonymous(engine, client):
    token = await _api_token(engine, roles=["r"])
    await _account(engine, disabled=True)
    h = {"Authorization": f"Bearer {token}"}
    assert await _slugs(client, h) == ["pub"]
    assert (await client.post("/api/datasets/priv/access", headers=h)).status_code == 401


# --- CLI ---------------------------------------------------------------------


@pytest_asyncio.fixture
async def cli_settings(tmp_path, monkeypatch, token_user):
    """Settings on a file database the CLI opens itself, with OIDC stubbed out."""
    from unittest.mock import AsyncMock

    from cell_explorer_api.cli import main as cli_main

    url = f"sqlite+aiosqlite:///{tmp_path / 'cli.db'}"
    eng = create_async_engine(url)
    async with eng.begin() as conn:
        await conn.run_sync(SQLModel.metadata.create_all)
    monkeypatch.setattr(cli_main, "load_auth_config", lambda: object())
    monkeypatch.setattr(cli_main, "ensure_fresh_access_token", AsyncMock(return_value=type("C", (), {"access_token": "tok"})()))
    monkeypatch.setattr("cell_explorer_api.auth.oidc.OidcClient.discover", AsyncMock())
    monkeypatch.setattr("cell_explorer_api.auth.oidc.OidcClient.fetch_jwks", AsyncMock())
    settings = Settings(
        database_url=url,
        keycloak_url="https://auth.example.com",
        keycloak_realm="test-realm",
        keycloak_client_id="test-client",
        keycloak_client_secret="test-secret",
        user_cache_ttl_seconds=0,
    )
    yield eng, settings
    await eng.dispose()


async def test_cli_user_has_app_granted_roles(cli_settings, token_user):
    from cell_explorer_api.cli.main import _load_user_from_auth

    eng, settings = cli_settings
    token_user["user"] = PERSON.model_copy(update={"roles": ["p"]})
    await _account(eng, roles=["r"])
    user = await _load_user_from_auth(settings)
    assert user.roles == ["p", "r"]
    assert user.username == "u@example.org"


async def test_cli_disabled_user_is_refused(cli_settings, monkeypatch):
    from typer.testing import CliRunner

    from cell_explorer_api.cli import main as cli_main
    from cell_explorer_api.services.users import AccountDisabled

    eng, settings = cli_settings
    await _account(eng, disabled=True)
    with pytest.raises(AccountDisabled):
        await cli_main._load_user_from_auth(settings)

    def _disabled():
        raise AccountDisabled("u1")

    monkeypatch.setattr(cli_main, "_load_user_sync", _disabled)
    for args in (["datasets"], ["ask", "priv", "hi"], ["repl", "priv"]):
        result = CliRunner().invoke(cli_main.app, args)
        assert result.exit_code == cli_main.ERR_ACCOUNT_DISABLED, args
        assert "Your account has been disabled" in result.stdout, args
