"""Admin visibility into columns that matched no facet definition."""

import pytest
import pytest_asyncio
from fastapi.testclient import TestClient
from sqlmodel import SQLModel
from sqlmodel.ext.asyncio.session import AsyncSession

from cell_explorer_api.config import Settings
from cell_explorer_api.db import create_engine
from cell_explorer_api.db.models import Dataset, DatasetMetadata, Datasource, DatasourceType
from cell_explorer_api.main import create_app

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
            d = Dataset(datasource_id=ds.id, name=slug, slug=slug,
                        path=f"{slug}.zarr", is_public=True)
            session.add(d)
            await session.flush()
            session.add(DatasetMetadata(
                dataset_id=d.id, status="ok",
                obs_facets={
                    "tissue": {"dtype": "categorical", "cardinality": 3, "values": []},
                    "seurat_clusters": {"dtype": "categorical", "cardinality": 9, "values": []},
                },
            ))
        await session.commit()
    app.state.db_engine = engine
    return app


def test_lists_only_columns_matching_no_definition(seeded_app):
    res = TestClient(seeded_app).get("/api/admin/facets/unmapped", headers=AUTH_HEADER)
    assert res.status_code == 200
    names = {r["name"]: r["dataset_count"] for r in res.json()["columns"]}
    assert "seurat_clusters" in names
    assert "tissue" not in names, "a mapped column is not unmapped"


def test_counts_datasets_carrying_each_column(seeded_app):
    res = TestClient(seeded_app).get("/api/admin/facets/unmapped", headers=AUTH_HEADER)
    names = {r["name"]: r["dataset_count"] for r in res.json()["columns"]}
    assert names["seurat_clusters"] == 2


def test_unmapped_respects_facet_columns(seeded_app):
    import asyncio

    from sqlmodel import select

    async def _set():
        async with AsyncSession(seeded_app.state.db_engine) as session:
            for d in (await session.exec(select(Dataset))).all():
                d.facet_columns = {"disease": "seurat_clusters"}
                session.add(d)
            await session.commit()

    asyncio.run(_set())
    res = TestClient(seeded_app).get("/api/admin/facets/unmapped", headers=AUTH_HEADER)
    names = {r["name"] for r in res.json()["columns"]}
    assert "seurat_clusters" not in names


def test_requires_admin_auth(seeded_app):
    # require_admin returns 403 for a missing credential in this codebase.
    assert TestClient(seeded_app).get("/api/admin/facets/unmapped").status_code == 403


def test_facet_definitions_lists_all(seeded_app):
    res = TestClient(seeded_app).get("/api/admin/facets/definitions", headers=AUTH_HEADER)
    assert res.status_code == 200
    facets = res.json()["facets"]
    assert facets == [
        {"key": "tissue", "label": "Tissue", "order": 10,
         "canonical": "tissue", "suggested": ["organ", "tissue_site"]},
        {"key": "cell_type", "label": "Cell type", "order": 20,
         "canonical": "cell_type", "suggested": ["celltype", "author_cell_type"]},
        {"key": "disease", "label": "Disease", "order": 30,
         "canonical": "disease", "suggested": ["condition"]},
        {"key": "assay", "label": "Assay", "order": 40,
         "canonical": "assay", "suggested": []},
    ]


def test_facet_definitions_follow_the_filters_table(seeded_app, edit_filter):
    engine = seeded_app.state.db_engine
    edit_filter(engine, "disease", enabled=False)
    edit_filter(engine, "grade", label="Grade", order=5, canonical="grade", suggested=["tumor_grade"])
    res = TestClient(seeded_app).get("/api/admin/facets/definitions", headers=AUTH_HEADER)
    facets = res.json()["facets"]
    assert [f["key"] for f in facets] == ["grade", "tissue", "cell_type", "assay"]
    assert facets[0] == {"key": "grade", "label": "Grade", "order": 5,
                         "canonical": "grade", "suggested": ["tumor_grade"]}


def test_unmapped_counts_columns_of_turned_off_filters(seeded_app, edit_filter):
    edit_filter(seeded_app.state.db_engine, "tissue", enabled=False)
    res = TestClient(seeded_app).get("/api/admin/facets/unmapped", headers=AUTH_HEADER)
    names = {r["name"] for r in res.json()["columns"]}
    assert "tissue" in names, "a turned-off filter tags nothing"


def test_unmapped_follows_added_filter(seeded_app, edit_filter):
    edit_filter(seeded_app.state.db_engine, "cluster", label="Cluster", order=50,
                canonical="seurat_clusters", suggested=[])
    res = TestClient(seeded_app).get("/api/admin/facets/unmapped", headers=AUTH_HEADER)
    names = {r["name"] for r in res.json()["columns"]}
    assert "seurat_clusters" not in names


def test_facet_definitions_requires_admin(seeded_app):
    assert TestClient(seeded_app).get("/api/admin/facets/definitions").status_code == 403
