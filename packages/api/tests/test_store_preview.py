"""Admin preview of an inactive store via the `store` query parameter."""

import time
import uuid
from datetime import datetime, timezone

import jwt
import pytest
import pytest_asyncio
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.serialization import (
    Encoding,
    NoEncryption,
    PrivateFormat,
    PublicFormat,
)
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import create_async_engine
from sqlmodel import SQLModel, select
from sqlmodel.ext.asyncio.session import AsyncSession

from cell_explorer_api.auth.models import User
from cell_explorer_api.auth.oidc import OidcClient
from cell_explorer_api.auth.optional import optional_auth
from cell_explorer_api.config import Settings
from cell_explorer_api.db.models import DatasetStoreMetadata, Datasource, DatasourceType
from cell_explorer_api.main import create_app
from cell_explorer_api.services.dataset_stores import add_store
from factories import make_dataset


def _metadata(n_obs: int, cell_types: list[str] | None = None) -> dict:
    facets = {}
    if cell_types is not None:
        facets = {"cell_type": {"dtype": "categorical", "cardinality": len(cell_types),
                                "values": cell_types}}
    return dict(
        n_obs=n_obs, n_vars=5, zarr_version=3,
        obsm_keys=[], obs_columns=["cell_type"], var_columns=[], layers=[],
        x_dtype="float32", x_encoding="array",
        fetched_at=datetime.now(timezone.utc).replace(tzinfo=None), status="ok",
        obs_facets=facets,
    )


@pytest_asyncio.fixture()
async def preview_app(monkeypatch, tmp_path, seed_filters):
    ds_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    key_file = tmp_path / "test_cdn_private.pem"
    key_file.write_bytes(ds_key.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption()))
    monkeypatch.setenv("DATASOURCE_TEST_CDN_PRIVATE_KEY_FILE", str(key_file))

    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    app = create_app(
        Settings(
            database_url="sqlite+aiosqlite://",
            keycloak_url="https://auth.example.com",
            keycloak_realm="test-realm",
            keycloak_client_id="test-client",
            keycloak_client_secret="test-secret",
        )
    )
    oidc: OidcClient = app.state.oidc
    oidc._apply_discovery({
        "issuer": "https://auth.example.com/realms/test-realm",
        "authorization_endpoint": "https://auth.example.com/realms/test-realm/protocol/openid-connect/auth",
        "token_endpoint": "https://auth.example.com/realms/test-realm/protocol/openid-connect/token",
        "jwks_uri": "https://auth.example.com/realms/test-realm/protocol/openid-connect/certs",
        "end_session_endpoint": "https://auth.example.com/realms/test-realm/protocol/openid-connect/logout",
    })
    oidc._jwks = {
        "test-kid": private_key.public_key().public_bytes(
            Encoding.PEM, PublicFormat.SubjectPublicKeyInfo
        )
    }

    engine = create_async_engine("sqlite+aiosqlite://")
    async with engine.begin() as conn:
        await conn.run_sync(SQLModel.metadata.create_all)
    async with AsyncSession(engine, expire_on_commit=False) as session:
        ds = Datasource(
            name="Test CDN", type=DatasourceType.HTTP_TOKEN,
            base_url="https://cdn.example.com", credential_ref="TEST_CDN",
        )
        session.add(ds)
        seed_filters(session)
        await session.flush()

        pub = await make_dataset(
            session, datasource=ds, slug="pub", is_public=True, path="pub/v1.zarr",
            metadata=_metadata(100, ["T"]), bindings={"disease": (None, "healthy")},
        )
        priv = await make_dataset(
            session, datasource=ds, slug="priv", is_public=False, path="priv/v1.zarr",
            required_roles=["lab-smith"],
        )
        other = await make_dataset(
            session, datasource=ds, slug="other", is_public=True, path="other/v1.zarr",
        )
        stores = {}
        for key, dataset in (("pub", pub), ("priv", priv), ("other", other)):
            stores[key] = await add_store(
                session, dataset, datasource_id=ds.id, path=f"{key}/v2.zarr"
            )
        session.add(DatasetStoreMetadata(store_id=stores["pub"].id, **_metadata(999, ["B", "NK"])))
        await session.commit()
        app.state.store_ids = {k: s.id for k, s in stores.items()}

    app.state.db_engine = engine
    app.state.test_rsa_private_key = private_key
    app.state.test_ds_public_pem = ds_key.public_key().public_bytes(
        Encoding.PEM, PublicFormat.SubjectPublicKeyInfo
    )
    return app


def _client(app, roles=None) -> TestClient:
    client = TestClient(app)
    if roles is not None:
        token = jwt.encode(
            {
                "sub": "user-123",
                "name": "Test User",
                "realm_access": {"roles": roles},
                "iss": "https://auth.example.com/realms/test-realm",
                "aud": "test-client",
                "exp": int(time.time()) + 300,
                "iat": int(time.time()),
            },
            app.state.test_rsa_private_key,
            algorithm="RS256",
            headers={"kid": "test-kid"},
        )
        client.cookies.set("cce_access", token)
    return client


def test_get_preview_uses_store_url_and_metadata(preview_app):
    client = _client(preview_app, ["admin"])
    sid = preview_app.state.store_ids["pub"]
    res = client.get(f"/api/datasets/pub?store={sid}")
    assert res.status_code == 200
    body = res.json()
    assert body["url"] == "https://cdn.example.com/pub/v2.zarr"
    assert body["metadata"]["n_obs"] == 999


def test_preview_filter_values_follow_the_previewed_store(preview_app):
    client = _client(preview_app, ["admin"])
    sid = preview_app.state.store_ids["pub"]
    preview = client.get(f"/api/datasets/pub?store={sid}").json()
    assert preview["filter_values"] == {"cell_type": ["B", "NK"], "disease": ["healthy"]}
    active = client.get("/api/datasets/pub").json()
    assert active["filter_values"] == {"cell_type": ["T"], "disease": ["healthy"]}


def test_preview_uses_the_draft_links_and_view(preview_app):
    import asyncio

    from cell_explorer_api.db.models import DatasetFieldBinding, DatasetStore

    sid = preview_app.state.store_ids["pub"]

    async def edit_draft():
        async with AsyncSession(preview_app.state.db_engine) as s:
            store = await s.get(DatasetStore, sid)
            store.default_view = {"pointSize": 3}
            s.add(store)
            row = (await s.exec(select(DatasetFieldBinding).where(
                DatasetFieldBinding.store_id == sid,
                DatasetFieldBinding.field_key == "disease"))).one()
            row.constant = "melanoma"
            s.add(row)
            await s.commit()

    asyncio.run(edit_draft())
    client = _client(preview_app, ["admin"])
    preview = client.get(f"/api/datasets/pub?store={sid}").json()
    assert preview["default_view"] == {"pointSize": 3}
    assert preview["filter_values"]["disease"] == ["melanoma"]
    active = client.get("/api/datasets/pub").json()
    assert active["default_view"] is None
    assert active["filter_values"]["disease"] == ["healthy"]


def test_preview_requires_admin(preview_app):
    sid = preview_app.state.store_ids["pub"]
    for client in (_client(preview_app), _client(preview_app, ["lab-smith"])):
        res = client.get(f"/api/datasets/pub?store={sid}")
        assert res.status_code == 403
        assert res.json() == {"detail": "Store preview requires admin"}
        res = client.post(f"/api/datasets/pub/access?store={sid}")
        assert res.status_code == 403


def test_preview_unknown_store_404(preview_app):
    client = _client(preview_app, ["admin"])
    bogus = uuid.uuid4()
    assert client.get(f"/api/datasets/pub?store={bogus}").status_code == 404
    assert client.post(f"/api/datasets/pub/access?store={bogus}").status_code == 404


def test_preview_store_of_other_dataset_404(preview_app):
    client = _client(preview_app, ["admin"])
    sid = preview_app.state.store_ids["other"]
    assert client.get(f"/api/datasets/pub?store={sid}").status_code == 404
    assert client.post(f"/api/datasets/pub/access?store={sid}").status_code == 404


def test_access_preview_mints_for_store_path(preview_app):
    client = _client(preview_app, ["admin", "lab-smith"])
    sid = preview_app.state.store_ids["priv"]
    res = client.post(f"/api/datasets/priv/access?store={sid}")
    assert res.status_code == 200
    decoded = jwt.decode(
        res.json()["token"], preview_app.state.test_ds_public_pem, algorithms=["RS256"]
    )
    assert decoded["path"] == "priv/v2.zarr"


def test_get_without_store_param_unchanged(preview_app):
    client = _client(preview_app)
    body = client.get("/api/datasets/pub").json()
    assert body["url"] == "https://cdn.example.com/pub/v1.zarr"
    assert body["metadata"]["n_obs"] == 100
    res = client.post("/api/datasets/pub/access")
    assert res.json()["url"] == "https://cdn.example.com/pub/v1.zarr"


def _mcp_admin_client(app) -> TestClient:
    app.dependency_overrides[optional_auth] = lambda: User(
        sub="mcp-1", roles=["admin"], via_mcp=True
    )
    return TestClient(app)


def test_preview_refused_for_mcp_admin(preview_app):
    client = _mcp_admin_client(preview_app)
    sid = preview_app.state.store_ids["pub"]
    res = client.get(f"/api/datasets/pub?store={sid}")
    assert res.status_code == 403
    assert res.json() == {"detail": "Store preview requires admin"}
    assert client.post(f"/api/datasets/pub/access?store={sid}").status_code == 403


def test_preview_hidden_dataset_404_for_mcp(preview_app):
    # priv is private with MCP off: hidden from MCP callers as nonexistent,
    # so a store parameter must not reveal it exists.
    client = _mcp_admin_client(preview_app)
    for store in (preview_app.state.store_ids["priv"], uuid.uuid4()):
        res = client.get(f"/api/datasets/priv?store={store}")
        assert res.status_code == 404
        assert res.json() == {"detail": "Dataset not found"}
        assert client.post(f"/api/datasets/priv/access?store={store}").status_code == 404
    assert client.get("/api/datasets/no-such?store=" + str(uuid.uuid4())).status_code == 404


@pytest.mark.asyncio
async def test_preview_descriptors_follow_selected_store(preview_app):
    sid = preview_app.state.store_ids["pub"]
    async with AsyncSession(preview_app.state.db_engine) as s:
        row = (
            await s.exec(select(DatasetStoreMetadata).where(DatasetStoreMetadata.store_id == sid))
        ).one()
        row.descriptors = {
            "x_value_type": "scaled", "gene_symbol_column": None,
            "gene_id_type": "symbol", "gene_reference": "unknown",
        }
        await s.commit()
    preview = _client(preview_app, ["admin"]).get(f"/api/datasets/pub?store={sid}").json()
    assert preview["metadata"]["descriptors"]["x_value_type"] == "scaled"
    active = _client(preview_app).get("/api/datasets/pub").json()
    assert active["metadata"]["descriptors"]["x_value_type"] == "unknown"
