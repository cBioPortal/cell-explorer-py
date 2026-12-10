"""Setting a dataset's facet_columns through the admin update."""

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

FACTS = {
    "cell_type": {"dtype": "categorical", "cardinality": 3, "values": ["a"]},
    "author_cell_type": {"dtype": "categorical", "cardinality": 3, "values": ["a"]},
    "barcode": {"dtype": "categorical", "cardinality": 5000, "values": None},
    "total_counts": {"dtype": "numeric", "cardinality": None, "values": None},
}


@pytest.fixture()
def app():
    return create_app(Settings(database_url="sqlite+aiosqlite://", admin_api_key=API_KEY))


@pytest_asyncio.fixture()
async def seeded_app(app):
    engine = create_engine("sqlite+aiosqlite://")
    async with engine.begin() as conn:
        await conn.run_sync(SQLModel.metadata.create_all)
    async with AsyncSession(engine, expire_on_commit=False) as session:
        ds = Datasource(name="CDN", type=DatasourceType.S3_CLOUDFRONT,
                        base_url="https://cdn.example.com")
        session.add(ds)
        await session.flush()
        for slug, facts in (("full", FACTS), ("empty", {})):
            d = Dataset(datasource_id=ds.id, name=slug, slug=slug,
                        path=f"{slug}.zarr", is_public=True)
            session.add(d)
            await session.flush()
            session.add(DatasetMetadata(dataset_id=d.id, status="ok", obs_facets=facts))
        await session.commit()
    app.state.db_engine = engine
    return app


def _put(app, slug, facet_columns):
    return TestClient(app).put(
        f"/api/admin/datasets/{slug}",
        json={"facet_columns": facet_columns},
        headers=AUTH_HEADER,
    )


def test_put_sets_and_clears_facet_columns(seeded_app):
    value = {"cell_type": "author_cell_type", "disease": None}
    res = _put(seeded_app, "full", value)
    assert res.status_code == 200
    assert res.json()["facet_columns"] == value
    res = _put(seeded_app, "full", {})
    assert res.status_code == 200
    assert res.json()["facet_columns"] == {}


def test_put_rejects_unknown_filter(seeded_app):
    res = _put(seeded_app, "full", {"sex": "cell_type"})
    assert res.status_code == 422
    assert res.json()["detail"] == "unknown filter: sex"


@pytest.mark.parametrize("column", ["barcode", "total_counts", "missing_col"])
def test_put_rejects_ineligible_column(seeded_app, column):
    res = _put(seeded_app, "full", {"tissue": column})
    assert res.status_code == 422
    assert res.json()["detail"] == f"{column} is not a categorical column with recorded values"


def test_put_rejects_one_column_for_two_filters(seeded_app):
    res = _put(seeded_app, "full", {"tissue": "author_cell_type", "cell_type": "author_cell_type"})
    assert res.status_code == 422
    assert res.json()["detail"] == "a column can feed only one filter: author_cell_type"


def test_put_rejects_dataset_without_column_facts(seeded_app):
    res = _put(seeded_app, "empty", {"tissue": "cell_type"})
    assert res.status_code == 422
    assert res.json()["detail"] == "refresh this dataset's metadata first"


def test_put_facet_columns_does_not_harvest(seeded_app, monkeypatch):
    async def boom(*a, **k):
        raise AssertionError("harvest must not run")

    monkeypatch.setattr("cell_explorer_api.routes.admin.harvest_and_store", boom)
    assert _put(seeded_app, "full", {"tissue": "cell_type"}).status_code == 200


def test_put_clears_mapping_without_column_facts(seeded_app):
    res = _put(seeded_app, "empty", {})
    assert res.status_code == 200
    assert res.json()["facet_columns"] == {}


def test_put_blocks_filter_without_column_facts(seeded_app):
    res = _put(seeded_app, "empty", {"disease": None})
    assert res.status_code == 200
    assert res.json()["facet_columns"] == {"disease": None}
    listed = TestClient(seeded_app).get("/api/admin/datasets", headers=AUTH_HEADER).json()
    empty = next(d for d in listed["datasets"] if d["slug"] == "empty")
    assert empty["facet_columns"] == {"disease": None}


def test_put_rejects_null_facet_columns(seeded_app):
    res = _put(seeded_app, "full", None)
    assert res.status_code == 422
    assert res.json()["detail"] == "facet_columns must be an object"
