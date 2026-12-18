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
        "constant": None, "values": ["a"], "problem": None, "id_column": None, "id_problem": None,
        "constant_term": None,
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
    res = _put(seeded_app, "full", "organism", "constant", term="NCBITaxon:9606")
    assert res.status_code == 200, res.text
    assert res.json()["constant"] == "Homo sapiens"
    assert res.json()["values"] == ["Homo sapiens"]
    assert _rows(seeded_app, "full")[0] == {"organism": (None, "Homo sapiens")}
    assert _put(seeded_app, "full", "organism", "auto").status_code == 200
    assert _rows(seeded_app, "full")[0] == {}


def test_constant_works_without_column_facts(seeded_app):
    assert _put(seeded_app, "empty", "organism", "constant", term="NCBITaxon:9606").status_code == 200


@pytest.fixture()
def grade(seeded_app, edit_filter):
    """A custom field: its constant is free text."""
    edit_filter(seeded_app.state.db_engine, "grade", label="Grade", order=50,
                canonical="grade", suggested=[])
    return seeded_app


@pytest.mark.parametrize("value", [None, "", "   ", "x" * 201])
def test_constant_rejects_blank_or_long(grade, value):
    extra = {} if value is None else {"constant": value}
    assert _put(grade, "full", "grade", "constant", **extra).status_code == 422


def test_constant_200_chars_ok(grade):
    assert _put(grade, "full", "grade", "constant", constant="x" * 200).status_code == 200


def test_custom_field_constant_refuses_a_term(grade):
    res = _put(grade, "full", "grade", "constant", term="x")
    assert (res.status_code, res.json()["detail"]) == (422, "Grade has no terms")


def test_unchanged_put_keeps_updated_at(seeded_app):
    assert _put(seeded_app, "full", "organism", "constant", term="NCBITaxon:9606").status_code == 200
    _, before = _rows(seeded_app, "full")
    assert _put(seeded_app, "full", "organism", "constant", term="NCBITaxon:9606").status_code == 200
    assert _put(seeded_app, "full", "tissue", "auto").status_code == 200  # no row, no change
    assert _rows(seeded_app, "full")[1] == before
    assert _put(seeded_app, "full", "organism", "constant", term="NCBITaxon:10090").status_code == 200
    assert _rows(seeded_app, "full")[1] > before


def test_switching_state_replaces_row(seeded_app):
    assert _col(seeded_app, "full", "tissue", "condition").status_code == 200
    assert _put(seeded_app, "full", "tissue", "constant", term="unknown").status_code == 200
    assert _rows(seeded_app, "full")[0] == {"tissue": (None, "unknown")}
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
    # Placeholders and organism ids need no ontology file.
    assert _put(seeded_app, "full", "organism", "constant", term="NCBITaxon:9606").status_code == 200
    assert _put(seeded_app, "full", "tissue", "constant", term="unknown").status_code == 200
    assert _put(seeded_app, "full", "disease", "constant", term="unknown").status_code == 200
    edit_filter(seeded_app.state.db_engine, "tissue", enabled=False)
    body = _admin_dataset(seeded_app, "full")
    assert _binding(body, "organism")["constant"] == "Homo sapiens"
    assert _binding(body, "tissue")["constant"] == "unknown"
    # Only enabled filters feed the public filter values: organism is no filter, tissue is off.
    public = TestClient(seeded_app).get("/api/datasets").json()["datasets"]
    values = next(d for d in public if d["slug"] == "full")["filter_values"]
    assert values["disease"] == ["unknown"], "a constant on an enabled filter is shown"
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


# --- A draft store's own links (?store=) ---

EXPLORABLE = dict(
    status="ok", n_obs=10, n_vars=5, zarr_version=3, x_encoding="array",
    obsm_keys=["X_umap"], obsm_ncols={"X_umap": 2}, var_columns=[], layers=[],
)
LIVE_VIEW = {"pointSize": 2}


def _cat(*values):
    return {"dtype": "categorical", "cardinality": len(values), "values": list(values)}


@pytest_asyncio.fixture()
async def draft_app(app, seed_filters):
    """Dataset `lv`: live store links cell_type to `ct`; a draft (a copy of live's
    links and view) whose file has `CellType` instead. Dataset `ot` is another one."""
    from cell_explorer_api.db.models import DatasetStoreMetadata, utcnow
    from cell_explorer_api.services.dataset_stores import add_store

    engine = create_engine("sqlite+aiosqlite://")
    async with engine.begin() as conn:
        await conn.run_sync(SQLModel.metadata.create_all)
    async with AsyncSession(engine, expire_on_commit=False) as session:
        ds = Datasource(name="CDN", type=DatasourceType.S3_CLOUDFRONT,
                        base_url="https://cdn.example.com")
        session.add(ds)
        seed_filters(session)
        await session.flush()
        lv = await make_dataset(
            session, datasource=ds, slug="lv", is_public=True, default_view=LIVE_VIEW,
            metadata=dict(EXPLORABLE, fetched_at=utcnow(), obs_columns=["ct"],
                          obs_facets={"ct": _cat("T")}),
            bindings={"cell_type": ("ct", None)},
        )
        draft = await add_store(session, lv, datasource_id=ds.id, path="lv/v2.zarr")
        session.add(DatasetStoreMetadata(
            store_id=draft.id, **EXPLORABLE, fetched_at=utcnow(), obs_columns=["CellType"],
            obs_facets={"CellType": _cat("B")},
        ))
        ot = await make_dataset(session, datasource=ds, slug="ot", is_public=True)
        await session.commit()
        app.state.ids = {
            "live": (await get_active_store(session, lv.id)).id,
            "draft": draft.id,
            "other": (await get_active_store(session, ot.id)).id,
        }
    app.state.db_engine = engine
    return app


def _store_listing(app, slug="lv"):
    res = TestClient(app).get(f"/api/admin/datasets/{slug}/stores", headers=AUTH_HEADER)
    assert res.status_code == 200, res.text
    return {s["id"]: s for s in res.json()["stores"]}


def _set_draft_cell_type(app):
    draft = app.state.ids["draft"]
    return TestClient(app).put(
        f"/api/admin/datasets/lv/fields/cell_type?store={draft}",
        json={"state": "column", "column": "CellType"}, headers=AUTH_HEADER,
    )


def test_set_binding_on_a_draft_leaves_live_alone(draft_app):
    res = _set_draft_cell_type(draft_app)
    assert res.status_code == 200, res.text
    assert (res.json()["column"], res.json()["values"]) == ("CellType", ["B"])
    public = TestClient(draft_app).get("/api/datasets/lv").json()
    assert public["filter_values"]["cell_type"] == ["T"], "visitors still see the live link"
    stores = _store_listing(draft_app)
    draft = _binding(stores[str(draft_app.state.ids["draft"])], "cell_type")
    live = _binding(stores[str(draft_app.state.ids["live"])], "cell_type")
    assert (draft["state"], draft["column"], draft["problem"]) == ("column", "CellType", None)
    assert (live["column"], live["problem"]) == ("ct", None)


def test_set_binding_on_a_draft_checks_the_draft_links(draft_app):
    """`already feeds` looks at the draft's rows, not live's."""
    draft = draft_app.state.ids["draft"]
    client = TestClient(draft_app)
    assert _set_draft_cell_type(draft_app).status_code == 200
    res = client.put(f"/api/admin/datasets/lv/fields/tissue?store={draft}",
                     json={"state": "column", "column": "CellType"}, headers=AUTH_HEADER)
    assert res.status_code == 422
    assert res.json()["detail"] == "CellType already feeds Cell type"


def test_reactivating_restores_old_links(draft_app):
    ids = {k: str(v) for k, v in draft_app.state.ids.items()}
    client = TestClient(draft_app)
    assert _set_draft_cell_type(draft_app).status_code == 200
    res = client.put(f"/api/admin/datasets/lv/stores/{ids['draft']}",
                     json={"default_view": {"pointSize": 5}}, headers=AUTH_HEADER)
    assert res.status_code == 200, res.text

    on = client.post(f"/api/admin/datasets/lv/stores/{ids['draft']}/activate", headers=AUTH_HEADER)
    assert on.status_code == 200, on.text
    assert _binding(on.json(), "cell_type")["column"] == "CellType"
    assert on.json()["default_view"] == {"pointSize": 5}

    back = client.post(f"/api/admin/datasets/lv/stores/{ids['live']}/activate", headers=AUTH_HEADER)
    assert back.status_code == 200, back.text
    assert _binding(back.json(), "cell_type")["column"] == "ct"
    assert back.json()["default_view"] == LIVE_VIEW
    assert _binding(_admin_dataset(draft_app, "lv"), "cell_type")["column"] == "ct"


def test_store_param_from_another_dataset_is_404(draft_app):
    client = TestClient(draft_app)
    other = draft_app.state.ids["other"]
    base = "/api/admin/datasets/lv"
    params = {"store": str(other)}
    results = [
        client.put(f"{base}/fields/cell_type", params=params,
                   json={"state": "auto"}, headers=AUTH_HEADER),
        client.get(f"{base}/value-map", params=params, headers=AUTH_HEADER),
        client.post(f"{base}/value-map/suggest", params=params, json={}, headers=AUTH_HEADER),
        client.post(f"{base}/value-map/cell_type/confirm", params=params, json={},
                    headers=AUTH_HEADER),
        client.get(f"{base}/conformance", params=params, headers=AUTH_HEADER),
    ]
    assert [r.status_code for r in results] == [404] * 5
    assert {r.json()["detail"] for r in results} == {"Store not found"}


def test_put_store_default_view(draft_app):
    draft = str(draft_app.state.ids["draft"])
    client = TestClient(draft_app)
    _, before = _rows(draft_app, "lv")
    view = {"colorBy": "category", "category": "CellType"}
    res = client.put(f"/api/admin/datasets/lv/stores/{draft}",
                     json={"default_view": view}, headers=AUTH_HEADER)
    assert res.status_code == 200, res.text
    assert res.json()["default_view"] == view
    assert _store_listing(draft_app)[draft]["default_view"] == view
    assert _admin_dataset(draft_app, "lv")["default_view"] == LIVE_VIEW
    assert _rows(draft_app, "lv")[1] > before

    bad = client.put(f"/api/admin/datasets/lv/stores/{draft}",
                     json={"default_view": {"colorBy": "gene"}}, headers=AUTH_HEADER)
    assert bad.status_code == 422
    assert bad.json()["detail"].startswith("invalid default_view: ")
    assert _store_listing(draft_app)[draft]["default_view"] == view

    cleared = client.put(f"/api/admin/datasets/lv/stores/{draft}",
                         json={"default_view": None}, headers=AUTH_HEADER)
    assert cleared.status_code == 200
    assert cleared.json()["default_view"] is None


def test_put_store_of_another_dataset_is_404(draft_app):
    other = draft_app.state.ids["other"]
    res = TestClient(draft_app).put(f"/api/admin/datasets/lv/stores/{other}",
                                    json={"default_view": None}, headers=AUTH_HEADER)
    assert res.status_code == 404


# --- The optional IDs column ("IDs from") ---

ID_FACTS = {
    "cell_type": _cat("T", "B"),
    "my_ids": _cat("CL:1", "CL:2"),
    "other_ids": _cat("X:1"),
    "total_counts": {"dtype": "numeric", "cardinality": None, "values": None},
}


@pytest_asyncio.fixture()
async def ids_app(app, seed_filters):
    """Dataset `ids`: cell_type (auto-matched), an IDs column, a numeric column."""
    engine = create_engine("sqlite+aiosqlite://")
    async with engine.begin() as conn:
        await conn.run_sync(SQLModel.metadata.create_all)
    async with AsyncSession(engine, expire_on_commit=False) as session:
        ds = Datasource(name="CDN", type=DatasourceType.S3_CLOUDFRONT,
                        base_url="https://cdn.example.com")
        session.add(ds)
        seed_filters(session)
        await session.flush()
        await make_dataset(session, datasource=ds, slug="ids", is_public=True,
                           metadata=dict(status="ok", obs_columns=list(ID_FACTS),
                                         obs_facets=ID_FACTS))
        await session.commit()
    app.state.db_engine = engine
    return app


def _ids(app, key, column, slug="ids"):
    return TestClient(app).put(
        f"/api/admin/datasets/{slug}/fields/{key}/id-column",
        json={"column": column}, headers=AUTH_HEADER,
    )


def _id_rows(app, slug="ids"):
    async def run():
        async with AsyncSession(app.state.db_engine) as session:
            ds = (await session.exec(select(Dataset).where(Dataset.slug == slug))).one()
            rows = (await session.exec(
                select(DatasetFieldBinding).where(
                    DatasetFieldBinding.store_id == (await get_active_store(session, ds.id)).id)
            )).all()
            return {r.field_key: (r.source_column, r.constant, r.id_column) for r in rows}

    return asyncio.run(run())


def test_set_id_column_on_a_column_field(ids_app):
    assert _col(ids_app, "ids", "tissue", "other_ids").status_code == 200
    res = _ids(ids_app, "tissue", "my_ids")
    assert res.status_code == 200, res.text
    assert (res.json()["id_column"], res.json()["id_problem"]) == ("my_ids", None)
    assert _binding(_admin_dataset(ids_app, "ids"), "tissue")["id_column"] == "my_ids"


def test_set_id_column_on_auto_field_pins_its_column(ids_app):
    res = _ids(ids_app, "cell_type", "my_ids")
    assert res.status_code == 200, res.text
    assert (res.json()["state"], res.json()["column"]) == ("column", "cell_type")
    assert _id_rows(ids_app)["cell_type"] == ("cell_type", None, "my_ids")


def test_id_column_rules(ids_app):
    assert _put(ids_app, "ids", "disease", "constant", term="unknown").status_code == 200
    res = _ids(ids_app, "disease", "my_ids")
    assert (res.status_code, res.json()["detail"]) == (422, "Disease reads from no column")
    res = _ids(ids_app, "tissue", "my_ids")
    assert (res.status_code, res.json()["detail"]) == (422, "Tissue reads from no column")
    res = _ids(ids_app, "cell_type", "nope")
    assert (res.status_code, res.json()["detail"]) == (
        422, "nope is not a categorical column in this version")
    res = _ids(ids_app, "cell_type", "total_counts")
    assert res.status_code == 422
    res = _ids(ids_app, "cell_type", "cell_type")
    assert (res.status_code, res.json()["detail"]) == (
        422, "cell_type is the column Cell type reads from")
    assert "cell_type" not in _id_rows(ids_app), "a refused save writes nothing"


def test_clearing_the_id_column(ids_app):
    assert _ids(ids_app, "cell_type", "my_ids").status_code == 200
    res = _ids(ids_app, "cell_type", None)
    assert res.status_code == 200, res.text
    assert res.json()["id_column"] is None
    assert _id_rows(ids_app)["cell_type"] == ("cell_type", None, None)
    assert _ids(ids_app, "disease", None).status_code == 200, "clearing is always allowed"


def test_changing_the_source_clears_a_stale_id_column(ids_app):
    assert _ids(ids_app, "cell_type", "my_ids").status_code == 200
    assert _put(ids_app, "ids", "cell_type", "constant", term="unknown").status_code == 200
    assert _id_rows(ids_app)["cell_type"] == (None, "unknown", None)

    assert _col(ids_app, "ids", "cell_type", "cell_type").status_code == 200
    assert _ids(ids_app, "cell_type", "my_ids").status_code == 200
    assert _col(ids_app, "ids", "cell_type", "my_ids").status_code == 200
    assert _id_rows(ids_app)["cell_type"] == ("my_ids", None, None), "a field is not its own IDs"

    assert _col(ids_app, "ids", "cell_type", "cell_type").status_code == 200
    assert _ids(ids_app, "cell_type", "other_ids").status_code == 200
    assert _col(ids_app, "ids", "cell_type", "my_ids").status_code == 200
    assert _id_rows(ids_app)["cell_type"] == ("my_ids", None, "other_ids"), "another column keeps it"

    assert _put(ids_app, "ids", "cell_type", "none").status_code == 200
    assert _id_rows(ids_app)["cell_type"] == (None, None, None)
    assert _ids(ids_app, "cell_type", None).status_code == 200
    assert _put(ids_app, "ids", "cell_type", "auto").status_code == 200
    assert "cell_type" not in _id_rows(ids_app)


def test_new_version_copies_id_column_and_reports_it_missing(ids_app):
    from cell_explorer_api.db.models import DatasetStoreMetadata
    from cell_explorer_api.services.dataset_stores import add_store

    assert _ids(ids_app, "cell_type", "my_ids").status_code == 200

    async def add():
        async with AsyncSession(ids_app.state.db_engine, expire_on_commit=False) as session:
            ds = (await session.exec(select(Dataset).where(Dataset.slug == "ids"))).one()
            live = await get_active_store(session, ds.id)
            draft = await add_store(session, ds, datasource_id=live.datasource_id,
                                    path="ids/v2.zarr", copy_from=live)
            facts = {"cell_type": ID_FACTS["cell_type"]}
            session.add(DatasetStoreMetadata(store_id=draft.id, status="ok",
                                             obs_columns=list(facts), obs_facets=facts))
            await session.commit()
            return draft.id

    draft = asyncio.run(add())
    stores = _store_listing(ids_app, "ids")
    b = _binding(stores[str(draft)], "cell_type")
    assert (b["column"], b["id_column"], b["id_problem"]) == ("cell_type", "my_ids", "missing")
