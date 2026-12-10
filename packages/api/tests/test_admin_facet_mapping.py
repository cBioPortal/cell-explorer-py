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
    "condition": {"dtype": "categorical", "cardinality": 2, "values": ["a"]},
    "barcode": {"dtype": "categorical", "cardinality": 5000, "values": None},
    "total_counts": {"dtype": "numeric", "cardinality": None, "values": None},
}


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


# --- Turned-off filters ---


def _admin_dataset(app, slug):
    res = TestClient(app).get("/api/admin/datasets", headers=AUTH_HEADER)
    return next(d for d in res.json()["datasets"] if d["slug"] == slug)


def _facets(dataset):
    return {c["name"]: c["facet"] for c in dataset["metadata"]["obs_columns"]}


def test_turning_filter_off_and_on_keeps_mapping(seeded_app, edit_filter):
    engine = seeded_app.state.db_engine
    assert _put(seeded_app, "full", {"cell_type": "author_cell_type"}).status_code == 200

    edit_filter(engine, "cell_type", enabled=False)
    off = _admin_dataset(seeded_app, "full")
    assert off["facet_columns"] == {"cell_type": "author_cell_type"}
    assert _facets(off)["author_cell_type"] is None, "a turned-off filter tags nothing"
    assert _facets(off)["cell_type"] is None

    edit_filter(engine, "cell_type", enabled=True)
    on = _admin_dataset(seeded_app, "full")
    assert on["facet_columns"] == {"cell_type": "author_cell_type"}
    assert _facets(on)["author_cell_type"] == "cell_type"


def test_put_keeps_stored_keys_of_turned_off_filters(seeded_app, edit_filter):
    assert _put(seeded_app, "full", {"disease": "condition", "tissue": None}).status_code == 200
    edit_filter(seeded_app.state.db_engine, "disease", enabled=False)

    res = _put(seeded_app, "full", {"cell_type": "author_cell_type"})
    assert res.status_code == 200, res.text
    assert res.json()["facet_columns"] == {"cell_type": "author_cell_type", "disease": "condition"}


def test_put_accepts_turned_off_key_unchanged(seeded_app, edit_filter):
    assert _put(seeded_app, "full", {"disease": "condition"}).status_code == 200
    edit_filter(seeded_app.state.db_engine, "disease", enabled=False)
    res = _put(seeded_app, "full", {"disease": "condition", "tissue": None})
    assert res.status_code == 200, res.text
    assert res.json()["facet_columns"] == {"disease": "condition", "tissue": None}


def test_put_rejects_changing_turned_off_filter(seeded_app, edit_filter):
    assert _put(seeded_app, "full", {"disease": "condition"}).status_code == 200
    edit_filter(seeded_app.state.db_engine, "disease", enabled=False)
    res = _put(seeded_app, "full", {"disease": None})
    assert res.status_code == 422
    assert res.json()["detail"] == "Disease is turned off"


def test_put_rejects_column_held_by_turned_off_filter(seeded_app, edit_filter):
    assert _put(seeded_app, "full", {"disease": "condition"}).status_code == 200
    edit_filter(seeded_app.state.db_engine, "disease", enabled=False)
    res = _put(seeded_app, "full", {"tissue": "condition"})
    assert res.status_code == 422
    assert res.json()["detail"] == (
        "a column can feed only one filter: condition (used by Disease, turned off)"
    )


def test_put_validates_against_added_filter(seeded_app, edit_filter):
    edit_filter(seeded_app.state.db_engine, "grade", label="Grade", order=50,
                canonical="grade", suggested=[])
    res = _put(seeded_app, "full", {"grade": "condition"})
    assert res.status_code == 200, res.text
    assert _facets(_admin_dataset(seeded_app, "full"))["condition"] == "grade"


def test_put_response_shows_turned_off_filter_column_untagged(seeded_app, edit_filter):
    assert _put(seeded_app, "full", {"disease": "condition"}).status_code == 200
    edit_filter(seeded_app.state.db_engine, "disease", enabled=False)
    res = _put(seeded_app, "full", {"cell_type": "author_cell_type"})
    assert res.status_code == 200, res.text
    assert _facets(res.json())["condition"] is None
    assert _facets(res.json())["author_cell_type"] == "cell_type"


def test_put_rejects_same_request_clash_with_turned_off_holder(seeded_app, edit_filter):
    assert _put(seeded_app, "full", {"disease": "condition"}).status_code == 200
    edit_filter(seeded_app.state.db_engine, "disease", enabled=False)
    res = _put(seeded_app, "full", {"disease": "condition", "tissue": "condition"})
    assert res.status_code == 422
    assert res.json()["detail"] == (
        "a column can feed only one filter: condition (used by Disease, turned off)"
    )
