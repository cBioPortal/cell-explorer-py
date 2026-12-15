"""Per-store descriptor overrides, effective values and the admin endpoints."""

import uuid
from datetime import datetime, timezone

import pytest
import pytest_asyncio
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import create_async_engine
from sqlmodel import SQLModel, select
from sqlmodel.ext.asyncio.session import AsyncSession

from cell_explorer_api.config import Settings
from cell_explorer_api.db.models import (
    Dataset,
    DatasetStore,
    DatasetStoreMetadata,
    Datasource,
    DatasourceType,
)
from cell_explorer_api.main import create_app
from cell_explorer_api.services.descriptors import effective_descriptors, validate_override
from factories import make_dataset

API_KEY = "test-admin-key"
AUTH = {"Authorization": f"Bearer {API_KEY}"}
DETECTED = {
    "x_value_type": "raw_counts",
    "gene_symbol_column": "feature_name",
    "gene_id_type": "ensembl",
    "gene_reference": "unknown",
    "ensembl_resolved_share": {"share": 0.4, "organism": "human", "release": "GENCODE v44"},
}


def _meta(**extra) -> dict:
    return dict(
        n_obs=10, n_vars=5, zarr_version=3, obsm_keys=[], obs_columns=["cell_type"],
        var_columns=["feature_name", "gene_symbols"], layers=[], x_dtype="float32",
        x_encoding="array", fetched_at=datetime.now(timezone.utc).replace(tzinfo=None),
        status="ok", obs_facets={}, **extra,
    )


def test_effective_override_null_means_var_index():
    eff = effective_descriptors(DETECTED, {"gene_symbol_column": None})
    assert eff["gene_symbol_column"] is None
    assert eff["x_value_type"] == "raw_counts"


def test_effective_without_detection_uses_defaults():
    assert effective_descriptors(None, {}) == {
        "x_value_type": "unknown",
        "gene_symbol_column": None,
        "gene_id_type": "unknown",
        "gene_reference": "unknown",
        "ensembl_resolved_share": None,
    }


def test_effective_partial_detected_fills_defaults():
    eff = effective_descriptors({"gene_symbol_column": "gene_name"}, {})
    assert eff["gene_symbol_column"] == "gene_name"
    assert eff["x_value_type"] == "unknown"


def test_validate_override_rules():
    cols = ["a", "b"]
    assert validate_override("gene_symbol_column", None, cols) is None
    assert validate_override("gene_symbol_column", "a", cols) == "a"
    with pytest.raises(ValueError, match="var column 'z' not in this store"):
        validate_override("gene_symbol_column", "z", cols)
    with pytest.raises(ValueError, match="refresh metadata first"):
        validate_override("gene_symbol_column", "a", None)
    assert validate_override("x_value_type", "scaled", cols) == "scaled"
    for bad in ("logged", "unknown"):
        with pytest.raises(ValueError):
            validate_override("x_value_type", bad, cols)
    with pytest.raises(ValueError):
        validate_override("gene_id_type", "unknown", cols)
    assert validate_override("gene_reference", "  cellxgene:5.0.0 ", cols) == "cellxgene:5.0.0"
    for bad in ("", "   ", "x" * 101, 5):
        with pytest.raises(ValueError):
            validate_override("gene_reference", bad, cols)


@pytest_asyncio.fixture()
async def ctx():
    app = create_app(Settings(database_url="sqlite+aiosqlite://", admin_api_key=API_KEY))
    engine = create_async_engine("sqlite+aiosqlite://")
    async with engine.begin() as conn:
        await conn.run_sync(SQLModel.metadata.create_all)
    async with AsyncSession(engine, expire_on_commit=False) as s:
        ds = Datasource(name="d", type=DatasourceType.S3_CLOUDFRONT, base_url="https://cdn.example.com")
        s.add(ds)
        await s.flush()
        d = await make_dataset(s, datasource=ds, slug="pub", is_public=True, metadata=_meta(descriptors=DETECTED))
        bare = await make_dataset(s, datasource=ds, slug="bare", is_public=True, metadata=None)
        store = (await s.exec(select(DatasetStore).where(DatasetStore.dataset_id == d.id))).one()
        bare_store = (await s.exec(select(DatasetStore).where(DatasetStore.dataset_id == bare.id))).one()
        await s.commit()
        ids = (str(store.id), str(bare_store.id))
    app.state.db_engine = engine
    return app, engine, ids


async def _updated_at(engine, slug="pub"):
    async with AsyncSession(engine) as s:
        return (await s.exec(select(Dataset).where(Dataset.slug == slug))).one().updated_at


def _url(sid, name):
    return f"/api/admin/datasets/pub/stores/{sid}/descriptors/{name}"


@pytest.mark.asyncio
async def test_put_override_flows_to_admin_and_public(ctx):
    app, engine, (sid, _) = ctx
    before = await _updated_at(engine)
    client = TestClient(app)
    res = client.put(_url(sid, "gene_symbol_column"), json={"value": "gene_symbols"}, headers=AUTH)
    assert res.status_code == 200, res.text
    d = res.json()["descriptors"]
    assert d["overrides"] == {"gene_symbol_column": "gene_symbols"}
    assert d["detected"] == DETECTED
    assert d["effective"]["gene_symbol_column"] == "gene_symbols"
    assert d["effective"]["ensembl_resolved_share"]["share"] == 0.4
    assert await _updated_at(engine) > before
    pub = client.get("/api/datasets/pub").json()
    assert pub["metadata"]["descriptors"]["gene_symbol_column"] == "gene_symbols"
    assert pub["metadata"]["descriptors"]["x_value_type"] == "raw_counts"


@pytest.mark.asyncio
async def test_put_null_overrides_to_var_index(ctx):
    app, _, (sid, _) = ctx
    res = TestClient(app).put(_url(sid, "gene_symbol_column"), json={"value": None}, headers=AUTH)
    assert res.status_code == 200
    assert res.json()["descriptors"]["overrides"] == {"gene_symbol_column": None}
    assert res.json()["descriptors"]["effective"]["gene_symbol_column"] is None


@pytest.mark.asyncio
async def test_put_invalid_values_422(ctx):
    app, _, (sid, _) = ctx
    c = TestClient(app)
    r = c.put(_url(sid, "gene_symbol_column"), json={"value": "nope"}, headers=AUTH)
    assert r.status_code == 422 and r.json()["detail"] == "var column 'nope' not in this store"
    assert c.put(_url(sid, "x_value_type"), json={"value": "logged"}, headers=AUTH).status_code == 422
    assert c.put(_url(sid, "gene_reference"), json={"value": ""}, headers=AUTH).status_code == 422
    assert c.put(_url(sid, "gene_reference"), json={"value": "x" * 101}, headers=AUTH).status_code == 422


@pytest.mark.asyncio
async def test_put_without_harvested_columns_422(ctx):
    app, _, (_, bare_sid) = ctx
    r = TestClient(app).put(
        f"/api/admin/datasets/bare/stores/{bare_sid}/descriptors/gene_symbol_column",
        json={"value": "a"}, headers=AUTH,
    )
    assert r.status_code == 422
    assert "refresh metadata first" in r.json()["detail"]


@pytest.mark.asyncio
async def test_unknown_name_and_store_404_and_auth(ctx):
    app, _, (sid, bare_sid) = ctx
    c = TestClient(app)
    assert c.put(_url(sid, "bogus"), json={"value": "x"}, headers=AUTH).status_code == 404
    assert c.delete(_url(sid, "bogus"), headers=AUTH).status_code == 404
    assert c.put(_url(bare_sid, "x_value_type"), json={"value": "scaled"}, headers=AUTH).status_code == 404
    assert c.put(_url(uuid.uuid4(), "x_value_type"), json={"value": "scaled"}, headers=AUTH).status_code == 404
    assert c.put(_url(sid, "x_value_type"), json={"value": "scaled"}).status_code in (401, 403)
    assert c.delete(_url(sid, "x_value_type")).status_code in (401, 403)


@pytest.mark.asyncio
async def test_delete_restores_detected_and_is_idempotent(ctx):
    app, engine, (sid, _) = ctx
    c = TestClient(app)
    c.put(_url(sid, "x_value_type"), json={"value": "scaled"}, headers=AUTH)
    res = c.delete(_url(sid, "x_value_type"), headers=AUTH)
    assert res.status_code == 200
    assert res.json()["descriptors"]["overrides"] == {}
    assert res.json()["descriptors"]["effective"]["x_value_type"] == "raw_counts"
    stamp = await _updated_at(engine)
    again = c.delete(_url(sid, "x_value_type"), headers=AUTH)
    assert again.status_code == 200
    assert await _updated_at(engine) == stamp


@pytest.mark.asyncio
async def test_identical_put_does_not_bump(ctx):
    app, engine, (sid, _) = ctx
    c = TestClient(app)
    c.put(_url(sid, "x_value_type"), json={"value": "scaled"}, headers=AUTH)
    stamp = await _updated_at(engine)
    c.put(_url(sid, "x_value_type"), json={"value": "scaled"}, headers=AUTH)
    assert await _updated_at(engine) == stamp


@pytest.mark.asyncio
async def test_store_list_includes_descriptors(ctx):
    app, _, (sid, _) = ctx
    stores = TestClient(app).get("/api/admin/datasets/pub/stores", headers=AUTH).json()["stores"]
    assert stores[0]["descriptors"]["effective"]["gene_id_type"] == "ensembl"


@pytest.mark.asyncio
async def test_store_without_metadata_has_null_descriptors(ctx):
    app, _, _ = ctx
    stores = TestClient(app).get("/api/admin/datasets/bare/stores", headers=AUTH).json()["stores"]
    assert stores[0]["descriptors"] is None


@pytest.mark.asyncio
async def test_put_body_without_value_422_and_no_change(ctx):
    app, engine, (sid, _) = ctx
    stamp = await _updated_at(engine)
    c = TestClient(app)
    for body in ({}, {"vlaue": "x"}):
        assert c.put(_url(sid, "gene_symbol_column"), json=body, headers=AUTH).status_code == 422
    assert await _updated_at(engine) == stamp
