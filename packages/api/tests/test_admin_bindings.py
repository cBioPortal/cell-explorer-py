"""Per-field bindings through the admin API, and the bindings in admin dataset responses."""

import asyncio

import pytest
import pytest_asyncio
from fastapi.testclient import TestClient
from sqlmodel import SQLModel
from sqlmodel.ext.asyncio.session import AsyncSession

from cell_explorer_api.config import Settings
from cell_explorer_api.db import create_engine
from sqlmodel import select

from cell_explorer_api.db.models import Dataset, DatasetFieldBinding, Datasource, DatasourceType
from cell_explorer_api.main import create_app
from cell_explorer_api.services.dataset_stores import get_active_store
from factories import make_dataset

API_KEY = "test-admin-key"
AUTH_HEADER = {"Authorization": f"Bearer {API_KEY}"}

FACTS = {
    "cell_type": {"dtype": "categorical", "cardinality": 3, "values": ["a"]},
    "author_cell_type": {"dtype": "categorical", "cardinality": 3, "values": ["a"]},
    "condition": {"dtype": "categorical", "cardinality": 2, "values": ["a"]},
    "big": {"dtype": "categorical", "cardinality": 300, "values": None},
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
            await make_dataset(session, datasource=ds, slug=slug, is_public=True,
                               metadata=dict(status="ok", obs_facets=facts))
        await session.commit()
    app.state.db_engine = engine
    return app


def _put(app, slug, key, state, **extra):
    return TestClient(app).put(
        f"/api/admin/datasets/{slug}/fields/{key}",
        json={"state": state, **extra},
        headers=AUTH_HEADER,
    )


def _col(app, slug, key, column):
    return _put(app, slug, key, "column", column=column)


def _admin_dataset(app, slug):
    res = TestClient(app).get("/api/admin/datasets", headers=AUTH_HEADER)
    return next(d for d in res.json()["datasets"] if d["slug"] == slug)


def _binding(dataset, key):
    return next(b for b in dataset["bindings"] if b["field"] == key)


def _facets(dataset):
    return {c["name"]: c["facet"] for c in dataset["metadata"]["obs_columns"]}


def _rows(app, slug):
    async def run():
        async with AsyncSession(app.state.db_engine) as session:
            ds = (await session.exec(select(Dataset).where(Dataset.slug == slug))).one()
            rows = (await session.exec(
                select(DatasetFieldBinding).where(
                    DatasetFieldBinding.store_id == (await get_active_store(session, ds.id)).id)
            )).all()
            return {r.field_key: (r.source_column, r.constant) for r in rows}, ds.updated_at

    return asyncio.run(run())


def test_put_sets_and_clears_binding(seeded_app):
    res = _col(seeded_app, "full", "cell_type", "author_cell_type")
    assert res.status_code == 200, res.text
    assert res.json() == {
        "field": "cell_type", "state": "column", "column": "author_cell_type",
        "constant": None, "values": ["a"], "problem": None,
    }
    res = _put(seeded_app, "full", "disease", "none")
    assert res.status_code == 200
    assert res.json()["state"] == "none"
    assert _rows(seeded_app, "full")[0] == {
        "cell_type": ("author_cell_type", None), "disease": (None, None),
    }
    res = _put(seeded_app, "full", "cell_type", "auto")
    assert res.status_code == 200
    assert res.json()["state"] == "auto"
    assert "cell_type" not in _rows(seeded_app, "full")[0]


def test_put_rejects_unknown_field(seeded_app):
    res = _col(seeded_app, "full", "nope", "cell_type")
    assert res.status_code == 404


def test_put_unknown_dataset(seeded_app):
    assert _put(seeded_app, "nope", "tissue", "auto").status_code == 404


@pytest.mark.parametrize("column", ["barcode", "total_counts", "missing_col"])
def test_put_rejects_ineligible_column(seeded_app, column):
    res = _col(seeded_app, "full", "tissue", column)
    assert res.status_code == 422
    assert res.json()["detail"] == f"{column} is not a categorical column with at most 1,000 categories"


def test_put_accepts_column_over_facet_cap_without_values(seeded_app):
    res = _col(seeded_app, "full", "tissue", "big")
    assert res.status_code == 200
    assert res.json()["column"] == "big"
    assert res.json()["values"] is None


def test_put_rejects_one_column_for_two_fields(seeded_app):
    assert _col(seeded_app, "full", "tissue", "author_cell_type").status_code == 200
    res = _col(seeded_app, "full", "cell_type", "author_cell_type")
    assert res.status_code == 422
    assert res.json()["detail"] == "author_cell_type already feeds Tissue"


def test_put_same_column_again_on_same_field_is_fine(seeded_app):
    assert _col(seeded_app, "full", "tissue", "author_cell_type").status_code == 200
    assert _col(seeded_app, "full", "tissue", "author_cell_type").status_code == 200


def test_put_rejects_dataset_without_column_facts(seeded_app):
    res = _col(seeded_app, "empty", "tissue", "cell_type")
    assert res.status_code == 422
    assert res.json()["detail"] == "refresh this dataset's metadata first"


def test_put_binding_does_not_harvest(seeded_app, monkeypatch):
    async def boom(*a, **k):
        raise AssertionError("harvest must not run")

    monkeypatch.setattr("cell_explorer_api.routes.admin.harvest_and_store", boom)
    assert _col(seeded_app, "full", "tissue", "cell_type").status_code == 200


def test_put_auto_without_column_facts(seeded_app):
    res = _put(seeded_app, "empty", "tissue", "auto")
    assert res.status_code == 200
    assert res.json()["state"] == "auto"


def test_put_blocks_field_without_column_facts(seeded_app):
    res = _put(seeded_app, "empty", "disease", "none")
    assert res.status_code == 200
    assert _binding(_admin_dataset(seeded_app, "empty"), "disease")["state"] == "none"


def test_put_column_requires_column(seeded_app):
    assert _put(seeded_app, "full", "tissue", "column").status_code == 422


def test_constant_set_and_clear(seeded_app):
    res = _put(seeded_app, "full", "organism", "constant", constant="  human ")
    assert res.status_code == 200
    assert res.json()["constant"] == "human"
    assert res.json()["values"] == ["human"]
    assert _rows(seeded_app, "full")[0] == {"organism": (None, "human")}
    assert _put(seeded_app, "full", "organism", "auto").status_code == 200
    assert _rows(seeded_app, "full")[0] == {}


def test_constant_works_without_column_facts(seeded_app):
    assert _put(seeded_app, "empty", "organism", "constant", constant="human").status_code == 200


@pytest.mark.parametrize("value", [None, "", "   ", "x" * 201])
def test_constant_rejects_blank_or_long(seeded_app, value):
    extra = {} if value is None else {"constant": value}
    assert _put(seeded_app, "full", "organism", "constant", **extra).status_code == 422


def test_constant_200_chars_ok(seeded_app):
    assert _put(seeded_app, "full", "organism", "constant", constant="x" * 200).status_code == 200


def test_unchanged_put_keeps_updated_at(seeded_app):
    assert _put(seeded_app, "full", "organism", "constant", constant="human").status_code == 200
    _, before = _rows(seeded_app, "full")
    assert _put(seeded_app, "full", "organism", "constant", constant="human").status_code == 200
    assert _put(seeded_app, "full", "tissue", "auto").status_code == 200  # no row, no change
    assert _rows(seeded_app, "full")[1] == before
    assert _put(seeded_app, "full", "organism", "constant", constant="mouse").status_code == 200
    assert _rows(seeded_app, "full")[1] > before


def test_switching_state_replaces_row(seeded_app):
    assert _col(seeded_app, "full", "tissue", "condition").status_code == 200
    assert _put(seeded_app, "full", "tissue", "constant", constant="lung").status_code == 200
    assert _rows(seeded_app, "full")[0] == {"tissue": (None, "lung")}
    assert _put(seeded_app, "full", "tissue", "none").status_code == 200
    assert _rows(seeded_app, "full")[0] == {"tissue": (None, None)}


def test_bindings_list_every_field_with_problem(seeded_app):
    body = _admin_dataset(seeded_app, "full")
    assert [b["field"] for b in body["bindings"]][:4] == ["tissue", "cell_type", "disease", "assay"]
    assert len(body["bindings"]) >= 9
    assert _binding(body, "cell_type")["state"] == "auto"
    assert _binding(body, "cell_type")["column"] == "cell_type"
    assert _binding(body, "tissue")["column"] is None

    async def bind():
        async with AsyncSession(seeded_app.state.db_engine) as session:
            ds = (await session.exec(select(Dataset).where(Dataset.slug == "full"))).one()
            store = await get_active_store(session, ds.id)
            session.add(DatasetFieldBinding(store_id=store.id, field_key="tissue", source_column="gone"))
            await session.commit()

    asyncio.run(bind())
    b = _binding(_admin_dataset(seeded_app, "full"), "tissue")
    assert (b["state"], b["column"], b["problem"]) == ("column", "gone", "missing")


def test_unharvested_dataset_bindings(seeded_app):
    body = _admin_dataset(seeded_app, "empty")
    assert all(b["state"] == "auto" and b["column"] is None for b in body["bindings"])


def test_constant_only_feeds_enabled_filters(seeded_app, edit_filter):
    assert _put(seeded_app, "full", "organism", "constant", constant="human").status_code == 200
    assert _put(seeded_app, "full", "tissue", "constant", constant="lung").status_code == 200
    assert _put(seeded_app, "full", "disease", "constant", constant="healthy").status_code == 200
    edit_filter(seeded_app.state.db_engine, "tissue", enabled=False)
    body = _admin_dataset(seeded_app, "full")
    assert _binding(body, "organism")["constant"] == "human"
    assert _binding(body, "tissue")["constant"] == "lung"
    # Only enabled filters feed the public filter values: organism is no filter, tissue is off.
    public = TestClient(seeded_app).get("/api/datasets").json()["datasets"]
    values = next(d for d in public if d["slug"] == "full")["filter_values"]
    assert values["disease"] == ["healthy"], "a constant on an enabled filter is shown"
    assert "organism" not in values
    assert "tissue" not in values


# --- Turned-off filters ---


def test_turning_filter_off_and_on_keeps_binding(seeded_app, edit_filter):
    engine = seeded_app.state.db_engine
    assert _col(seeded_app, "full", "cell_type", "author_cell_type").status_code == 200

    edit_filter(engine, "cell_type", enabled=False)
    off = _admin_dataset(seeded_app, "full")
    assert _binding(off, "cell_type")["column"] == "author_cell_type"
    assert _facets(off)["author_cell_type"] is None, "a turned-off filter tags nothing"
    assert _facets(off)["cell_type"] is None

    edit_filter(engine, "cell_type", enabled=True)
    on = _admin_dataset(seeded_app, "full")
    assert _binding(on, "cell_type")["column"] == "author_cell_type"
    assert _facets(on)["author_cell_type"] == "cell_type"


def test_put_rejects_column_held_by_turned_off_filter(seeded_app, edit_filter):
    assert _col(seeded_app, "full", "disease", "condition").status_code == 200
    edit_filter(seeded_app.state.db_engine, "disease", enabled=False)
    res = _col(seeded_app, "full", "tissue", "condition")
    assert res.status_code == 422
    assert res.json()["detail"] == "condition already feeds Disease"


def test_put_binds_added_custom_filter(seeded_app, edit_filter):
    edit_filter(seeded_app.state.db_engine, "grade", label="Grade", order=50,
                canonical="grade", suggested=[])
    res = _col(seeded_app, "full", "grade", "condition")
    assert res.status_code == 200, res.text
    assert _facets(_admin_dataset(seeded_app, "full"))["condition"] == "grade"


def test_put_response_shows_turned_off_filter_column_untagged(seeded_app, edit_filter):
    assert _col(seeded_app, "full", "disease", "condition").status_code == 200
    edit_filter(seeded_app.state.db_engine, "disease", enabled=False)
    assert _col(seeded_app, "full", "cell_type", "author_cell_type").status_code == 200
    body = _admin_dataset(seeded_app, "full")
    assert _facets(body)["condition"] is None
    assert _facets(body)["author_cell_type"] == "cell_type"


def test_requires_admin_auth(seeded_app):
    res = TestClient(seeded_app).put(
        "/api/admin/datasets/full/fields/tissue", json={"state": "auto"}
    )
    assert res.status_code == 403
