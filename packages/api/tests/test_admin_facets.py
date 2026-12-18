"""Admin visibility into columns no field is bound to."""

import pytest
import pytest_asyncio
from fastapi.testclient import TestClient
from sqlmodel import SQLModel
from sqlmodel.ext.asyncio.session import AsyncSession

from cell_explorer_api.config import Settings
from cell_explorer_api.db import create_engine
from cell_explorer_api.db.models import Dataset, DatasetFieldBinding, Datasource, DatasourceType
from cell_explorer_api.main import create_app
from cell_explorer_api.services.dataset_stores import get_active_store
from factories import make_dataset

API_KEY = "test-admin-key"
AUTH_HEADER = {"Authorization": f"Bearer {API_KEY}"}


@pytest.fixture()
def app():
    return create_app(Settings(database_url="sqlite+aiosqlite://", admin_api_key=API_KEY))


@pytest_asyncio.fixture()
async def seeded_app(app, seed_filters):
    engine = create_engine("sqlite+aiosqlite://")
    async with engine.begin() as conn:
        await conn.run_sync(SQLModel.metadata.create_all)
    async with AsyncSession(engine, expire_on_commit=False) as session:
        ds = Datasource(name="CDN", type=DatasourceType.S3_CLOUDFRONT,
                        base_url="https://cdn.example.com")
        session.add(ds)
        seed_filters(session)
        await session.flush()
        for slug in ("a", "b"):
            await make_dataset(session, datasource=ds, slug=slug, is_public=True, metadata=dict(
                status="ok",
                obs_facets={
                    "tissue": {"dtype": "categorical", "cardinality": 3, "values": []},
                    "seurat_clusters": {"dtype": "categorical", "cardinality": 9, "values": []},
                },
            ))
        await session.commit()
    app.state.db_engine = engine
    return app


def test_lists_only_columns_no_field_uses(seeded_app):
    res = TestClient(seeded_app).get("/api/admin/fields/unbound-columns", headers=AUTH_HEADER)
    assert res.status_code == 200
    names = {r["name"]: r["dataset_count"] for r in res.json()["columns"]}
    assert "seurat_clusters" in names
    assert "tissue" not in names, "a bound column is not unbound"


def test_counts_datasets_carrying_each_column(seeded_app):
    res = TestClient(seeded_app).get("/api/admin/fields/unbound-columns", headers=AUTH_HEADER)
    names = {r["name"]: r["dataset_count"] for r in res.json()["columns"]}
    assert names["seurat_clusters"] == 2


def test_unbound_respects_bindings(seeded_app):
    import asyncio

    from sqlmodel import select

    async def _set():
        async with AsyncSession(seeded_app.state.db_engine) as session:
            for d in (await session.exec(select(Dataset))).all():
                store = await get_active_store(session, d.id)
                session.add(DatasetFieldBinding(
                    store_id=store.id, field_key="disease", source_column="seurat_clusters"))
            await session.commit()

    asyncio.run(_set())
    res = TestClient(seeded_app).get("/api/admin/fields/unbound-columns", headers=AUTH_HEADER)
    names = {r["name"] for r in res.json()["columns"]}
    assert "seurat_clusters" not in names


def test_requires_admin_auth(seeded_app):
    # require_admin returns 403 for a missing credential in this codebase.
    assert TestClient(seeded_app).get("/api/admin/fields/unbound-columns").status_code == 403


def test_unbound_excludes_columns_of_turned_off_filters(seeded_app, edit_filter):
    edit_filter(seeded_app.state.db_engine, "tissue", enabled=False)
    res = TestClient(seeded_app).get("/api/admin/fields/unbound-columns", headers=AUTH_HEADER)
    names = {r["name"] for r in res.json()["columns"]}
    assert "tissue" not in names, "a turned-off filter still holds its column"


def test_unbound_counts_column_with_a_problem_binding(seeded_app):
    import asyncio

    from sqlmodel import select

    async def _set():
        async with AsyncSession(seeded_app.state.db_engine) as session:
            for d in (await session.exec(select(Dataset))).all():
                store = await get_active_store(session, d.id)
                session.add(DatasetFieldBinding(store_id=store.id, field_key="tissue", source_column="gone"))
            await session.commit()

    asyncio.run(_set())
    res = TestClient(seeded_app).get("/api/admin/fields/unbound-columns", headers=AUTH_HEADER)
    names = {r["name"] for r in res.json()["columns"]}
    assert "tissue" in names, "a binding that cannot be used feeds nothing, so tissue is free"


def test_unbound_follows_added_filter(seeded_app, edit_filter):
    edit_filter(seeded_app.state.db_engine, "cluster", label="Cluster", order=50,
                canonical="seurat_clusters", suggested=[])
    res = TestClient(seeded_app).get("/api/admin/fields/unbound-columns", headers=AUTH_HEADER)
    names = {r["name"] for r in res.json()["columns"]}
    assert "seurat_clusters" not in names
