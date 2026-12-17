"""Admin settings for priority filters, and the public filter list."""

import pytest
import pytest_asyncio
from fastapi.testclient import TestClient
from sqlmodel import SQLModel, select
from sqlmodel.ext.asyncio.session import AsyncSession

from cell_explorer_api.config import Settings
from cell_explorer_api.db import create_engine
from cell_explorer_api.db.models import DatasetFieldBinding, Datasource, DatasourceType, utcnow
from cell_explorer_api.main import create_app
from factories import make_dataset

API_KEY = "test-admin-key"
AUTH = {"Authorization": f"Bearer {API_KEY}"}

FACTS = {
    "tissue": {"dtype": "categorical", "cardinality": 3, "values": ["a"]},
    "grade": {"dtype": "categorical", "cardinality": 3, "values": ["a"]},
}


@pytest_asyncio.fixture()
async def app(seed_filters):
    app = create_app(Settings(database_url="sqlite+aiosqlite://", admin_api_key=API_KEY))
    engine = create_engine("sqlite+aiosqlite://")
    async with engine.begin() as conn:
        await conn.run_sync(SQLModel.metadata.create_all)
    async with AsyncSession(engine, expire_on_commit=False) as session:
        ds = Datasource(name="CDN", type=DatasourceType.S3_CLOUDFRONT,
                        base_url="https://cdn.example.com")
        session.add(ds)
        seed_filters(session)
        await session.flush()
        await make_dataset(session, datasource=ds, slug="d", is_public=True, metadata=dict(
            n_obs=8, n_vars=3, zarr_version=3, obsm_keys=[],
            obs_columns=list(FACTS), var_columns=[], layers=[], x_dtype="float32",
            x_encoding="array", fetched_at=utcnow(), status="ok", obs_facets=FACTS,
        ))
        await session.commit()
    app.state.db_engine = engine
    return app


@pytest.fixture()
def client(app):
    return TestClient(app)


def _keys(res):
    return [f["key"] for f in res.json()["filters"]]


def _keys(res):
    return [f["key"] for f in res.json()["filters"]]


def test_admin_list_returns_all_filters_ordered(client):
    res = client.get("/api/admin/filters", headers=AUTH)
    assert res.status_code == 200
    assert _keys(res) == ["tissue", "cell_type", "disease", "assay"]
    assert res.json()["filters"][0] == {"key": "tissue", "label": "Tissue", "order": 10, "enabled": True}


def test_admin_endpoints_require_admin(client):
    assert client.get("/api/admin/filters").status_code in (401, 403)
    assert client.post("/api/admin/filters", json={"field": "sex"}).status_code in (401, 403)
    assert client.put("/api/admin/filters/tissue", json={"enabled": True}).status_code in (401, 403)
    assert client.put("/api/admin/filters/order", json={"keys": []}).status_code in (401, 403)


def test_add_field_as_filter(client):
    res = client.post("/api/admin/filters", json={"field": "sex"}, headers=AUTH)
    assert res.status_code == 201, res.text
    assert res.json() == {"key": "sex", "label": "Sex", "order": 50, "enabled": True}
    assert _keys(client.get("/api/admin/filters", headers=AUTH))[-1] == "sex"
    assert "sex" in _keys(client.get("/api/filters"))


def test_add_unknown_field_404(client):
    assert client.post("/api/admin/filters", json={"field": "nope"}, headers=AUTH).status_code == 404


def test_add_existing_filter_409(client):
    assert client.post("/api/admin/filters", json={"field": "tissue"}, headers=AUTH).status_code == 409


def test_custom_field_added_as_filter_tags_dataset_column(client):
    new = {"key": "grade", "label": "Grade", "canonical": "grade", "suggested": []}
    assert client.post("/api/admin/fields", json=new, headers=AUTH).status_code == 201
    assert client.post("/api/admin/filters", json={"field": "grade"}, headers=AUTH).status_code == 201
    cols = client.get("/api/datasets/d").json()["metadata"]["obs_columns"]
    assert {c["name"]: c["facet"] for c in cols}["grade"] == "grade"


def test_label_comes_from_field(client):
    assert client.put("/api/admin/fields/tissue", json={"label": "Organ"}, headers=AUTH).status_code == 200
    pub = client.get("/api/filters").json()["filters"]
    assert pub[0] == {"key": "tissue", "label": "Organ", "order": 10}
    assert client.get("/api/admin/filters", headers=AUTH).json()["filters"][0]["label"] == "Organ"


def test_update_filter_only_toggles_enabled(client):
    res = client.put("/api/admin/filters/tissue", headers=AUTH, json={"enabled": False})
    assert res.status_code == 200
    assert res.json() == {"key": "tissue", "label": "Tissue", "order": 10, "enabled": False}


def test_update_unknown_key_404(client):
    assert client.put("/api/admin/filters/nope", headers=AUTH,
                      json={"enabled": False}).status_code == 404


def test_toggle_off_hides_from_public_list(client):
    res = client.put("/api/admin/filters/assay", headers=AUTH, json={"enabled": False})
    assert res.status_code == 200 and res.json()["enabled"] is False
    assert client.get("/api/filters").json() == {"filters": [
        {"key": "tissue", "label": "Tissue", "order": 10},
        {"key": "cell_type", "label": "Cell type", "order": 20},
        {"key": "disease", "label": "Disease", "order": 30},
    ]}
    assert _keys(client.get("/api/admin/filters", headers=AUTH))[-1] == "assay"


def test_filter_toggle_keeps_binding(client, app):
    import asyncio

    async def bindings():
        async with AsyncSession(app.state.db_engine) as s:
            return [(b.field_key, b.source_column) for b in (await s.exec(select(DatasetFieldBinding))).all()]

    async def add():
        async with AsyncSession(app.state.db_engine) as s:
            from cell_explorer_api.db.models import Dataset
            from cell_explorer_api.services.dataset_stores import get_active_store
            ds = (await s.exec(select(Dataset))).first()
            store = await get_active_store(s, ds.id)
            s.add(DatasetFieldBinding(store_id=store.id, field_key="tissue", source_column="grade"))
            await s.commit()

    asyncio.run(add())
    before = asyncio.run(bindings())
    assert before == [("tissue", "grade")]
    for enabled in (False, True):
        assert client.put("/api/admin/filters/tissue", headers=AUTH,
                          json={"enabled": enabled}).status_code == 200
    assert asyncio.run(bindings()) == before


def test_public_list_needs_no_auth(client):
    assert client.get("/api/filters").status_code == 200


def test_cannot_turn_off_last_enabled_filter(client):
    for key in ("tissue", "cell_type", "disease"):
        assert client.put(f"/api/admin/filters/{key}", headers=AUTH,
                          json={"enabled": False}).status_code == 200
    res = client.put("/api/admin/filters/assay", headers=AUTH, json={"enabled": False})
    assert res.status_code == 422
    assert res.json()["detail"] == "at least one filter must stay on"


def test_reorder(client):
    keys = ["assay", "disease", "cell_type", "tissue"]
    res = client.put("/api/admin/filters/order", headers=AUTH, json={"keys": keys})
    assert res.status_code == 200, res.text
    assert _keys(res) == keys
    assert [f["order"] for f in res.json()["filters"]] == [10, 20, 30, 40]
    assert [f["key"] for f in client.get("/api/filters").json()["filters"]] == keys


@pytest.mark.parametrize("keys", [["tissue"], ["tissue", "tissue", "cell_type", "disease"],
                                  ["tissue", "cell_type", "disease", "assay", "x"],
                                  ["tissue", "cell_type", "disease", "nope"]])
def test_reorder_must_list_every_filter_once(client, keys):
    res = client.put("/api/admin/filters/order", headers=AUTH, json={"keys": keys})
    assert res.status_code == 422
    assert res.json()["detail"] == "order must list every filter exactly once"
