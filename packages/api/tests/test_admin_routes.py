"""Tests for admin CRUD endpoints."""

import pytest
import pytest_asyncio
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import create_async_engine
from sqlmodel import SQLModel
from sqlmodel.ext.asyncio.session import AsyncSession

from cell_explorer_api.config import Settings
from cell_explorer_api.db.models import (
    DATASOURCE_TYPE_DESCRIPTIONS, Dataset, DatasetFieldBinding, Datasource, DatasourceType,
)
from cell_explorer_api.main import create_app
from cell_explorer_api.services.dataset_stores import get_active_store

API_KEY = "test-admin-key"
AUTH_HEADER = {"Authorization": f"Bearer {API_KEY}"}


@pytest.fixture()
def app():
    settings = Settings(
        database_url="sqlite+aiosqlite://",
        admin_api_key=API_KEY,
    )
    return create_app(settings)


@pytest_asyncio.fixture()
async def ready_app(app, seed_filters):
    """App with tables created and the default filters seeded."""
    engine = create_async_engine("sqlite+aiosqlite://")
    async with engine.begin() as conn:
        await conn.run_sync(SQLModel.metadata.create_all)
    async with AsyncSession(engine) as session:
        seed_filters(session)
        await session.commit()
    app.state.db_engine = engine
    return app


@pytest_asyncio.fixture()
async def seeded_app(ready_app):
    """App with a datasource pre-seeded."""
    engine = ready_app.state.db_engine
    async with AsyncSession(engine) as session:
        ds = Datasource(
            name="Test CDN",
            type=DatasourceType.S3_CLOUDFRONT,
            base_url="https://cdn.example.com",
            credential_ref="TEST_CDN",
        )
        session.add(ds)
        await session.commit()
        await session.refresh(ds)
        ready_app.state.test_datasource_id = str(ds.id)
    return ready_app


# --- Datasource CRUD ---

def test_create_datasource(ready_app):
    client = TestClient(ready_app)
    response = client.post(
        "/api/admin/datasources",
        json={
            "name": "New CDN",
            "type": "s3_cloudfront",
            "base_url": "https://new.cdn.net",
            "credential_ref": "NEW_CDN",
        },
        headers=AUTH_HEADER,
    )
    assert response.status_code == 201
    data = response.json()
    assert data["name"] == "New CDN"
    assert data["type"] == "s3_cloudfront"
    assert data["type_description"] == "S3 behind CloudFront. Private datasets get signed cookies."
    assert "id" in data


def test_create_datasource_with_internal_base_url(ready_app):
    client = TestClient(ready_app)
    response = client.post(
        "/api/admin/datasources",
        json={
            "name": "Compose Split",
            "type": "http_token",
            "base_url": "http://localhost:8002",
            "internal_base_url": "http://zarr-server:8000",
        },
        headers=AUTH_HEADER,
    )
    assert response.status_code == 201, response.text
    data = response.json()
    assert data["base_url"] == "http://localhost:8002"
    assert data["internal_base_url"] == "http://zarr-server:8000"
    assert data["type_description"] == "HTTP server behind a token proxy. Private datasets get a signed JWT."


def test_update_datasource_internal_base_url(seeded_app):
    ds_id = seeded_app.state.test_datasource_id
    client = TestClient(seeded_app)
    response = client.put(
        f"/api/admin/datasources/{ds_id}",
        json={"internal_base_url": "http://zarr-server:8000"},
        headers=AUTH_HEADER,
    )
    assert response.status_code == 200, response.text
    assert response.json()["internal_base_url"] == "http://zarr-server:8000"


def test_list_datasources(seeded_app):
    client = TestClient(seeded_app)
    response = client.get("/api/admin/datasources", headers=AUTH_HEADER)
    assert response.status_code == 200
    data = response.json()
    assert len(data["datasources"]) == 1
    assert data["datasources"][0]["name"] == "Test CDN"
    source = data["datasources"][0]
    assert source["type_description"] == DATASOURCE_TYPE_DESCRIPTIONS[DatasourceType(source["type"])]


def test_update_datasource(seeded_app):
    ds_id = seeded_app.state.test_datasource_id
    client = TestClient(seeded_app)
    response = client.put(
        f"/api/admin/datasources/{ds_id}",
        json={"name": "Updated CDN"},
        headers=AUTH_HEADER,
    )
    assert response.status_code == 200
    assert response.json()["name"] == "Updated CDN"
    assert response.json()["type_description"]


def test_delete_datasource(seeded_app):
    ds_id = seeded_app.state.test_datasource_id
    client = TestClient(seeded_app)
    response = client.delete(f"/api/admin/datasources/{ds_id}", headers=AUTH_HEADER)
    assert response.status_code == 204
    listed = client.get("/api/admin/datasources", headers=AUTH_HEADER).json()
    assert listed["datasources"] == []


@pytest.mark.parametrize(
    ("slugs", "detail"),
    [(("one",), "Datasource still has 1 store"), (("one", "two"), "Datasource still has 2 stores")],
)
def test_delete_datasource_in_use_is_refused(seeded_app, slugs, detail):
    ds_id = seeded_app.state.test_datasource_id
    client = TestClient(seeded_app)
    for slug in slugs:
        created = client.post(
            "/api/admin/datasets",
            json={"datasource_id": ds_id, "name": slug, "slug": slug, "path": f"{slug}.zarr", "is_public": True},
            headers=AUTH_HEADER,
        )
        assert created.status_code == 201, created.text
    response = client.delete(f"/api/admin/datasources/{ds_id}", headers=AUTH_HEADER)
    assert response.status_code == 409
    assert response.json()["detail"] == detail
    assert len(client.get("/api/admin/datasources", headers=AUTH_HEADER).json()["datasources"]) == 1
    assert client.get("/api/datasets/one").status_code == 200


@pytest.mark.parametrize("ds_id", ["00000000-0000-0000-0000-000000000000", "not-a-uuid"])
def test_delete_datasource_not_found(ready_app, ds_id):
    client = TestClient(ready_app)
    response = client.delete(f"/api/admin/datasources/{ds_id}", headers=AUTH_HEADER)
    assert response.status_code == 404


def test_every_datasource_type_has_a_description():
    for member in DatasourceType:
        assert DATASOURCE_TYPE_DESCRIPTIONS[member].strip()


def test_admin_requires_auth(ready_app):
    client = TestClient(ready_app)
    response = client.get("/api/admin/datasources")
    assert response.status_code == 403


# --- Dataset CRUD ---

def test_create_dataset(seeded_app):
    ds_id = seeded_app.state.test_datasource_id
    client = TestClient(seeded_app)
    response = client.post(
        "/api/admin/datasets",
        json={
            "datasource_id": ds_id,
            "name": "Test Atlas",
            "slug": "test-atlas",
            "path": "datasets/test.zarr",
            "is_public": True,
        },
        headers=AUTH_HEADER,
    )
    assert response.status_code == 201
    data = response.json()
    assert data["slug"] == "test-atlas"


def test_list_datasets_includes_private(seeded_app):
    ds_id = seeded_app.state.test_datasource_id
    client = TestClient(seeded_app)
    client.post(
        "/api/admin/datasets",
        json={
            "datasource_id": ds_id,
            "name": "Private Atlas",
            "slug": "private-atlas",
            "path": "datasets/private.zarr",
            "is_public": False,
            "required_roles": ["lab-smith"],
        },
        headers=AUTH_HEADER,
    )
    response = client.get("/api/admin/datasets", headers=AUTH_HEADER)
    assert response.status_code == 200
    data = response.json()
    assert len(data["datasets"]) == 1
    assert data["datasets"][0]["slug"] == "private-atlas"
    assert data["datasets"][0]["required_roles"] == ["lab-smith"]


def test_create_dataset_duplicate_slug(seeded_app):
    ds_id = seeded_app.state.test_datasource_id
    client = TestClient(seeded_app)
    payload = {
        "datasource_id": ds_id,
        "name": "Atlas",
        "slug": "same-slug",
        "path": "datasets/a.zarr",
        "is_public": True,
    }
    client.post("/api/admin/datasets", json=payload, headers=AUTH_HEADER)
    response = client.post("/api/admin/datasets", json=payload, headers=AUTH_HEADER)
    assert response.status_code == 409


def test_update_dataset(seeded_app):
    ds_id = seeded_app.state.test_datasource_id
    client = TestClient(seeded_app)
    # Create first
    client.post(
        "/api/admin/datasets",
        json={
            "datasource_id": ds_id,
            "name": "Original",
            "slug": "update-me",
            "path": "datasets/x.zarr",
            "is_public": False,
            "required_roles": ["lab-a"],
        },
        headers=AUTH_HEADER,
    )
    # Update
    response = client.put(
        "/api/admin/datasets/update-me",
        json={"name": "Updated", "required_roles": ["lab-a", "lab-b"]},
        headers=AUTH_HEADER,
    )
    assert response.status_code == 200
    data = response.json()
    assert data["name"] == "Updated"
    assert data["required_roles"] == ["lab-a", "lab-b"]


def test_delete_dataset(seeded_app):
    ds_id = seeded_app.state.test_datasource_id
    client = TestClient(seeded_app)
    client.post(
        "/api/admin/datasets",
        json={
            "datasource_id": ds_id,
            "name": "Delete Me",
            "slug": "delete-me",
            "path": "datasets/d.zarr",
            "is_public": True,
        },
        headers=AUTH_HEADER,
    )
    response = client.delete("/api/admin/datasets/delete-me", headers=AUTH_HEADER)
    assert response.status_code == 204
    # Verify it's gone
    response = client.get("/api/datasets/delete-me")
    assert response.status_code == 404


# --- chat_enabled field ---

def test_admin_create_dataset_with_chat_enabled(seeded_app):
    """Admin POST /datasets accepts chat_enabled and round-trips it."""
    ds_id = seeded_app.state.test_datasource_id
    client = TestClient(seeded_app)
    response = client.post(
        "/api/admin/datasets",
        headers=AUTH_HEADER,
        json={
            "datasource_id": ds_id,
            "name": "Chat Demo",
            "slug": "chat-demo",
            "path": "demo.zarr",
            "is_public": True,
            "chat_enabled": True,
        },
    )
    assert response.status_code == 201, response.text
    assert response.json()["chat_enabled"] is True


def test_admin_update_dataset_toggles_chat_enabled(seeded_app):
    """Admin PUT /datasets/{slug} can toggle chat_enabled."""
    ds_id = seeded_app.state.test_datasource_id
    client = TestClient(seeded_app)
    # Create with chat_enabled=True first
    client.post(
        "/api/admin/datasets",
        headers=AUTH_HEADER,
        json={
            "datasource_id": ds_id,
            "name": "Toggle Chat",
            "slug": "toggle-chat",
            "path": "toggle.zarr",
            "is_public": True,
            "chat_enabled": True,
        },
    )
    response = client.put(
        "/api/admin/datasets/toggle-chat",
        headers=AUTH_HEADER,
        json={"chat_enabled": False},
    )
    assert response.status_code == 200
    assert response.json()["chat_enabled"] is False


def test_admin_create_dataset_chat_enabled_defaults_false(seeded_app):
    """chat_enabled defaults to False when not provided."""
    ds_id = seeded_app.state.test_datasource_id
    client = TestClient(seeded_app)
    response = client.post(
        "/api/admin/datasets",
        headers=AUTH_HEADER,
        json={
            "datasource_id": ds_id,
            "name": "X",
            "slug": "x-default",
            "path": "x.zarr",
        },
    )
    assert response.status_code == 201
    assert response.json()["chat_enabled"] is False


# --- prompt_addendum field ---


def test_create_dataset_with_prompt_addendum(seeded_app):
    """POST /admin/datasets stores prompt_addendum and surfaces it on response."""
    ds_id = seeded_app.state.test_datasource_id
    client = TestClient(seeded_app)
    response = client.post(
        "/api/admin/datasets",
        json={
            "datasource_id": ds_id,
            "name": "Test",
            "slug": "test-with-addendum",
            "path": "test.zarr",
            "prompt_addendum": "Important: cells were sorted on CD45 first.",
        },
        headers=AUTH_HEADER,
    )
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["prompt_addendum"] == "Important: cells were sorted on CD45 first."


def test_create_dataset_prompt_addendum_defaults_null(seeded_app):
    """prompt_addendum is null when not supplied on create."""
    ds_id = seeded_app.state.test_datasource_id
    client = TestClient(seeded_app)
    response = client.post(
        "/api/admin/datasets",
        json={
            "datasource_id": ds_id,
            "name": "No-Addendum-Default",
            "slug": "no-addendum-default",
            "path": "no-addendum.zarr",
        },
        headers=AUTH_HEADER,
    )
    assert response.status_code == 201, response.text
    assert response.json()["prompt_addendum"] is None


def test_update_dataset_prompt_addendum(seeded_app):
    """PUT updates only prompt_addendum; other fields unchanged."""
    ds_id = seeded_app.state.test_datasource_id
    client = TestClient(seeded_app)
    # Create a dataset with no addendum first
    create_resp = client.post(
        "/api/admin/datasets",
        json={
            "datasource_id": ds_id,
            "name": "No-Addendum",
            "slug": "no-addendum",
            "path": "no-addendum.zarr",
        },
        headers=AUTH_HEADER,
    )
    assert create_resp.status_code == 201
    created = create_resp.json()
    assert created["prompt_addendum"] is None
    # Update only prompt_addendum
    response = client.put(
        "/api/admin/datasets/no-addendum",
        json={"prompt_addendum": "Curator notes here."},
        headers=AUTH_HEADER,
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["prompt_addendum"] == "Curator notes here."
    # Other fields kept their previous values
    assert body["name"] == created["name"]
    assert body["path"] == created["path"]


def test_get_datasets_includes_prompt_addendum(seeded_app):
    """GET /admin/datasets surfaces prompt_addendum on each row."""
    ds_id = seeded_app.state.test_datasource_id
    client = TestClient(seeded_app)
    # Create a dataset with an addendum
    create_resp = client.post(
        "/api/admin/datasets",
        json={
            "datasource_id": ds_id,
            "name": "Has-Addendum",
            "slug": "has-addendum",
            "path": "has-addendum.zarr",
            "prompt_addendum": "Sample curator note.",
        },
        headers=AUTH_HEADER,
    )
    assert create_resp.status_code == 201
    response = client.get("/api/admin/datasets", headers=AUTH_HEADER)
    assert response.status_code == 200
    body = response.json()
    rows = {d["slug"]: d for d in body["datasets"]}
    assert "has-addendum" in rows
    assert "prompt_addendum" in rows["has-addendum"]
    assert rows["has-addendum"]["prompt_addendum"] == "Sample curator note."


def test_update_dataset_with_valid_default_view(seeded_app):
    client = TestClient(seeded_app)
    ds_id = seeded_app.state.test_datasource_id
    client.post(
        "/api/admin/datasets",
        headers=AUTH_HEADER,
        json={"datasource_id": ds_id, "name": "D", "slug": "d", "path": "d.zarr"},
    )
    resp = client.put(
        "/api/admin/datasets/d",
        headers=AUTH_HEADER,
        json={"default_view": {"colorBy": "category", "category": "cell_type"}},
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["default_view"] == {"colorBy": "category", "category": "cell_type"}


def test_update_dataset_with_invalid_default_view_returns_422(seeded_app):
    client = TestClient(seeded_app)
    ds_id = seeded_app.state.test_datasource_id
    client.post(
        "/api/admin/datasets",
        headers=AUTH_HEADER,
        json={"datasource_id": ds_id, "name": "D", "slug": "d", "path": "d.zarr"},
    )
    resp = client.put(
        "/api/admin/datasets/d",
        headers=AUTH_HEADER,
        json={"default_view": {"colorBy": "gene"}},  # missing companion 'gene'
    )
    assert resp.status_code == 422, resp.text


def test_create_dataset_with_valid_default_view(seeded_app):
    client = TestClient(seeded_app)
    ds_id = seeded_app.state.test_datasource_id
    resp = client.post(
        "/api/admin/datasets",
        headers=AUTH_HEADER,
        json={
            "datasource_id": ds_id,
            "name": "D",
            "slug": "d",
            "path": "d.zarr",
            "default_view": {"colorBy": "category", "category": "cell_type"},
        },
    )
    assert resp.status_code == 201, resp.text
    assert resp.json()["default_view"] == {"colorBy": "category", "category": "cell_type"}


def test_create_dataset_with_invalid_default_view_returns_422(seeded_app):
    client = TestClient(seeded_app)
    ds_id = seeded_app.state.test_datasource_id
    resp = client.post(
        "/api/admin/datasets",
        headers=AUTH_HEADER,
        json={
            "datasource_id": ds_id,
            "name": "D",
            "slug": "d",
            "path": "d.zarr",
            "default_view": {"colorBy": "gene"},  # missing companion 'gene'
        },
    )
    assert resp.status_code == 422, resp.text


# --- anonymous_chat field ---

def _create(client, ds_id, slug, **extra):
    return client.post(
        "/api/admin/datasets",
        headers=AUTH_HEADER,
        json={"datasource_id": ds_id, "name": slug, "slug": slug, "path": f"{slug}.zarr",
              "is_public": True, "chat_enabled": True, **extra},
    )


def test_admin_dataset_anonymous_chat_defaults_false(seeded_app):
    client = TestClient(seeded_app)
    response = _create(client, seeded_app.state.test_datasource_id, "anon-default")
    assert response.status_code == 201, response.text
    assert response.json()["anonymous_chat"] is False


def test_admin_put_sets_anonymous_chat(seeded_app):
    client = TestClient(seeded_app)
    _create(client, seeded_app.state.test_datasource_id, "anon-toggle")
    response = client.put(
        "/api/admin/datasets/anon-toggle", headers=AUTH_HEADER, json={"anonymous_chat": True},
    )
    assert response.status_code == 200, response.text
    assert response.json()["anonymous_chat"] is True


def test_admin_dataset_includes_bindings(seeded_app):
    import asyncio
    from datetime import datetime, timezone

    from sqlmodel import select

    from factories import make_dataset

    async def _seed():
        async with AsyncSession(seeded_app.state.db_engine) as session:
            ds = (await session.exec(select(Datasource))).first()
            facts = {"dtype": "categorical", "cardinality": 3, "values": ["a"]}
            await make_dataset(
                session, datasource=ds, name="M", slug="m",
                is_public=True,
                metadata=dict(
                    status="ok", n_obs=1, n_vars=1, zarr_version=3,
                    obsm_keys=[], obs_columns=[], var_columns=[], layers=[],
                    fetched_at=datetime.now(timezone.utc).replace(tzinfo=None),
                    obs_facets={"cell_type": facts, "author_cell_type": facts},
                ),
            )
            m = (await session.exec(select(Dataset).where(Dataset.slug == "m"))).one()
            session.add(DatasetFieldBinding(
                store_id=(await get_active_store(session, m.id)).id,
                field_key="cell_type", source_column="author_cell_type"))
            await session.commit()

    asyncio.run(_seed())
    res = TestClient(seeded_app).get("/api/admin/datasets", headers=AUTH_HEADER)
    assert res.status_code == 200
    body = res.json()["datasets"][0]
    binding = next(b for b in body["bindings"] if b["field"] == "cell_type")
    assert (binding["state"], binding["column"]) == ("column", "author_cell_type")
    cols = {c["name"]: c for c in body["metadata"]["obs_columns"]}
    assert cols["author_cell_type"]["facet"] == "cell_type"
    assert cols["cell_type"]["facet"] is None


def test_admin_dataset_list_does_not_load_value_facts(seeded_app, monkeypatch):
    """Value facts can be large and the admin list never uses them: the query defers them."""
    import asyncio
    from datetime import datetime, timezone

    from sqlalchemy import inspect
    from sqlmodel import select

    from cell_explorer_api.routes import admin as routes
    from factories import make_dataset

    async def _seed():
        async with AsyncSession(seeded_app.state.db_engine) as session:
            ds = (await session.exec(select(Datasource))).first()
            await make_dataset(
                session, datasource=ds, name="M", slug="m", is_public=True,
                metadata=dict(
                    status="ok", n_obs=1, n_vars=1, zarr_version=3,
                    obsm_keys=[], obs_columns=[], var_columns=[], layers=[],
                    fetched_at=datetime.now(timezone.utc).replace(tzinfo=None),
                    value_facts={"cell_type": {"values": ["SECRET-VALUE"]}},
                    uns_facts={"schema_version": "SECRET-UNS"},
                ),
            )
            await session.commit()

    asyncio.run(_seed())
    seen = []
    original = routes._dataset_to_admin_response

    async def spy(db, dataset, store, metadata, *args, **kwargs):
        if metadata is not None:
            seen.append(inspect(metadata).unloaded)
        return await original(db, dataset, store, metadata, *args, **kwargs)

    monkeypatch.setattr(routes, "_dataset_to_admin_response", spy)
    res = TestClient(seeded_app).get("/api/admin/datasets", headers=AUTH_HEADER)
    assert res.status_code == 200, res.text
    assert seen and all({"value_facts", "uns_facts"} <= unloaded for unloaded in seen)
