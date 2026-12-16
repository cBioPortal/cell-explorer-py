"""The public dataset API's metadata field."""

import pytest
import pytest_asyncio
from fastapi.testclient import TestClient
from datetime import datetime, timezone

from sqlmodel import SQLModel
from sqlmodel.ext.asyncio.session import AsyncSession

from cell_explorer_api.config import Settings
from cell_explorer_api.db import create_engine
from cell_explorer_api.db.models import (
    Datasource,
    DatasourceType,
)
from cell_explorer_api.main import create_app
from factories import make_dataset


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


@pytest.fixture()
def app():
    return create_app(Settings(database_url="sqlite+aiosqlite://"))


@pytest_asyncio.fixture()
async def seeded_app(app, seed_filters):
    """Four datasets: harvested, harvest-then-failed, never harvested, and
    partially-populated (a row that should never occur from a real harvest,
    but must still not be served as real metadata if it does)."""
    engine = create_engine("sqlite+aiosqlite://")
    async with engine.begin() as conn:
        await conn.run_sync(SQLModel.metadata.create_all)
    async with AsyncSession(engine) as session:
        ds = Datasource(
            name="CDN", type=DatasourceType.S3_CLOUDFRONT, base_url="https://cdn.example.com"
        )
        session.add(ds)
        seed_filters(session)
        await session.flush()

        metadata = {}
        metadata["harvested"] = dict(
            n_obs=12, n_vars=5, zarr_version=3,
            obsm_keys=["X_umap"], obs_columns=["cell_type"], var_columns=["feature_name"],
            layers=["counts"], x_dtype="float32", x_encoding="array",
            fetched_at=_utcnow(), status="ok",
            obs_facets={
                "tissue": {"dtype": "categorical", "cardinality": 3,
                           "values": ["lung", "liver", "brain"]},
                "organ_unknown": {"dtype": "categorical", "cardinality": 2,
                                  "values": ["a", "b"]},
                "n_counts": {"dtype": "numeric", "cardinality": None, "values": None},
            },
        )
        metadata["mapped"] = dict(
            n_obs=12, n_vars=5, zarr_version=3,
            obsm_keys=[], obs_columns=["cell_type"], var_columns=[],
            layers=[], x_dtype="float32", x_encoding="array",
            fetched_at=_utcnow(), status="ok",
            obs_facets={
                "cell_type": {"dtype": "categorical", "cardinality": 3,
                              "values": ["a", "b", "c"]},
                "author_cell_type": {"dtype": "categorical", "cardinality": 3,
                                     "values": ["a", "b", "c"]},
                "sex": {"dtype": "categorical", "cardinality": 2, "values": ["F", "M"]},
            },
        )
        metadata["stale"] = dict(
            n_obs=99, n_vars=7, zarr_version=2,
            fetched_at=_utcnow(),
            status="error", error="boom at https://internal.example.com",
        )
        metadata["never"] = dict(status="error", error="never worked")
        metadata["partial"] = dict(
            n_obs=42, fetched_at=_utcnow(),
            status="error", error="partial write",
        )
        for slug in ("harvested", "stale", "never", "partial", "mapped"):
            await make_dataset(
                session, datasource=ds, name=slug.title(), slug=slug, is_public=True,
                bindings=(
                    {"cell_type": ("author_cell_type", None)} if slug == "mapped" else {}
                ),
                metadata=metadata[slug],
            )
        await make_dataset(
            session, datasource=ds, name="No Facets", slug="no-facets", is_public=True,
            metadata=dict(
                n_obs=8, n_vars=3, zarr_version=3,
                obsm_keys=[], obs_columns=["tissue", "n_counts"], var_columns=["feature_name"],
                layers=[], x_dtype="float32", x_encoding="array",
                fetched_at=_utcnow(), status="ok",
                obs_facets={},
            ),
        )
        await session.commit()
    app.state.db_engine = engine
    return app


def _by_slug(client: TestClient) -> dict:
    res = client.get("/api/datasets")
    assert res.status_code == 200
    return {d["slug"]: d for d in res.json()["datasets"]}


def test_metadata_present_after_successful_harvest(seeded_app):
    datasets = _by_slug(TestClient(seeded_app))
    metadata = datasets["harvested"]["metadata"]
    assert metadata["n_obs"] == 12
    assert metadata["n_vars"] == 5
    assert metadata["obsm_keys"] == ["X_umap"]
    assert metadata["fetched_at"]


def test_metadata_retained_when_latest_attempt_failed(seeded_app):
    datasets = _by_slug(TestClient(seeded_app))
    assert datasets["stale"]["metadata"]["n_obs"] == 99


def test_metadata_null_when_never_harvested(seeded_app):
    datasets = _by_slug(TestClient(seeded_app))
    assert datasets["never"]["metadata"] is None


def test_metadata_null_when_partially_populated(seeded_app):
    datasets = _by_slug(TestClient(seeded_app))
    assert datasets["partial"]["metadata"] is None, (
        "a partially-populated row must not be served as real metadata"
    )


def test_status_and_error_never_exposed_publicly(seeded_app):
    body = TestClient(seeded_app).get("/api/datasets").text
    assert "internal.example.com" not in body
    for dataset in TestClient(seeded_app).get("/api/datasets").json()["datasets"]:
        metadata = dataset["metadata"]
        if metadata is not None:
            assert "status" not in metadata
            assert "error" not in metadata


def test_single_dataset_route_includes_metadata(seeded_app):
    res = TestClient(seeded_app).get("/api/datasets/harvested")
    assert res.status_code == 200
    assert res.json()["metadata"]["n_obs"] == 12


def _cols(client: TestClient, slug: str) -> dict:
    datasets = _by_slug(client)
    return {c["name"]: c for c in datasets[slug]["metadata"]["obs_columns"]}


def test_obs_columns_are_objects_not_strings(seeded_app):
    cols = _cols(TestClient(seeded_app), "harvested")
    assert cols["tissue"]["dtype"] == "categorical"
    assert cols["tissue"]["values"] == ["lung", "liver", "brain"]


def test_a_known_column_carries_its_canonical_facet(seeded_app):
    cols = _cols(TestClient(seeded_app), "harvested")
    assert cols["tissue"]["facet"] == "tissue"


def test_an_unmapped_column_is_served_with_a_null_facet(seeded_app):
    # It must still appear — absent would mean "no such column", which is false.
    cols = _cols(TestClient(seeded_app), "harvested")
    assert cols["organ_unknown"]["facet"] is None
    assert cols["organ_unknown"]["values"] == ["a", "b"]


def test_public_columns_follow_bindings(seeded_app):
    cols = _cols(TestClient(seeded_app), "mapped")
    assert cols["author_cell_type"]["facet"] == "cell_type"
    assert cols["cell_type"]["facet"] is None
    assert cols["sex"]["facet"] is None


def test_name_is_the_real_column_not_the_canonical_key(seeded_app):
    cols = _cols(TestClient(seeded_app), "harvested")
    assert "tissue" in cols


def test_numeric_columns_carry_no_values(seeded_app):
    cols = _cols(TestClient(seeded_app), "harvested")
    assert cols["n_counts"]["values"] is None
    assert cols["n_counts"]["facet"] is None


def test_empty_obs_facets_falls_back_to_bare_column_list(seeded_app):
    # A row with empty obs_facets (e.g. harvested from a store with no
    # consolidated metadata) must still report its obs_columns, resolved as
    # ObsColumnInfo objects — not silently drop them.
    cols = _cols(TestClient(seeded_app), "no-facets")
    assert set(cols.keys()) == {"tissue", "n_counts"}
    assert cols["tissue"] == {
        "name": "tissue", "dtype": "string", "cardinality": None,
        "values": None, "facet": "tissue",
    }
    assert cols["n_counts"]["facet"] is None


def test_status_and_error_still_never_exposed(seeded_app):
    body = TestClient(seeded_app).get("/api/datasets").text
    assert "internal.example.com" not in body
    for dataset in TestClient(seeded_app).get("/api/datasets").json()["datasets"]:
        md = dataset["metadata"]
        if md is not None:
            assert "status" not in md and "error" not in md


def test_public_columns_follow_added_filter(seeded_app, edit_filter):
    edit_filter(seeded_app.state.db_engine, "organ", label="Organ", order=50,
                canonical="organ_unknown", suggested=[])
    cols = _cols(TestClient(seeded_app), "harvested")
    assert cols["organ_unknown"]["facet"] == "organ"


def test_turned_off_filter_tags_nothing_publicly(seeded_app, edit_filter):
    edit_filter(seeded_app.state.db_engine, "tissue", enabled=False)
    cols = _cols(TestClient(seeded_app), "harvested")
    assert cols["tissue"]["facet"] is None
    detail = TestClient(seeded_app).get("/api/datasets/harvested").json()
    assert {c["name"]: c["facet"] for c in detail["metadata"]["obs_columns"]}["tissue"] is None


# --- filter_values: the homepage's filter values per dataset ---


def _facet_values_for(columns: list[dict]) -> dict[str, list[str]]:
    """The frontend's old derivation (facetValuesFor): tagged categorical columns with values."""
    by_facet: dict[str, list[dict]] = {}
    for c in columns:
        if not c["facet"] or c["dtype"] != "categorical" or not c["values"]:
            continue
        by_facet.setdefault(c["facet"], []).append(c)
    out = {}
    for key, candidates in by_facet.items():
        canonical = [c for c in candidates if c["name"] == key]
        values = list(dict.fromkeys(v for c in (canonical or candidates) for v in c["values"]))
        if values:
            out[key] = values
    return out


def _bind(app, slug, key, column=None, constant=None):
    """Write one binding row directly (as the admin PUT would)."""
    import asyncio

    from sqlmodel import select

    from cell_explorer_api.db.models import Dataset, DatasetFieldBinding
    from cell_explorer_api.services.dataset_stores import get_active_store

    async def run():
        async with AsyncSession(app.state.db_engine) as session:
            ds = (await session.exec(select(Dataset).where(Dataset.slug == slug))).one()
            store = await get_active_store(session, ds.id)
            session.add(DatasetFieldBinding(
                store_id=store.id, field_key=key, source_column=column, constant=constant,
            ))
            await session.commit()

    asyncio.run(run())


def test_filter_values_match_column_tags(seeded_app):
    datasets = _by_slug(TestClient(seeded_app))
    for slug, dataset in datasets.items():
        metadata = dataset["metadata"]
        expected = _facet_values_for(metadata["obs_columns"]) if metadata else {}
        assert dataset["filter_values"] == expected, slug
    assert datasets["harvested"]["filter_values"] == {"tissue": ["lung", "liver", "brain"]}
    assert datasets["mapped"]["filter_values"] == {"cell_type": ["a", "b", "c"]}
    assert datasets["no-facets"]["filter_values"] == {}
    assert datasets["never"]["filter_values"] == {}


def test_single_dataset_carries_filter_values(seeded_app):
    body = TestClient(seeded_app).get("/api/datasets/mapped").json()
    assert body["filter_values"] == {"cell_type": ["a", "b", "c"]}


def test_constant_on_an_enabled_filter_is_a_filter_value(seeded_app):
    _bind(seeded_app, "harvested", "disease", constant="healthy")
    datasets = _by_slug(TestClient(seeded_app))
    assert datasets["harvested"]["filter_values"] == {
        "tissue": ["lung", "liver", "brain"], "disease": ["healthy"],
    }


def test_never_harvested_dataset_with_a_constant(seeded_app, edit_filter):
    _bind(seeded_app, "never", "organism", constant="Homo sapiens")
    assert _by_slug(TestClient(seeded_app))["never"]["filter_values"] == {}, "organism is no filter"
    edit_filter(seeded_app.state.db_engine, "organism", order=50)
    assert _by_slug(TestClient(seeded_app))["never"]["filter_values"] == {
        "organism": ["Homo sapiens"],
    }


def test_catalogue_does_not_load_value_facts(seeded_app, monkeypatch):
    """Value facts can be large and the public response never uses them: both queries defer them."""
    import asyncio

    from sqlalchemy import inspect
    from sqlmodel import select

    from cell_explorer_api.db.models import DatasetStoreMetadata
    from cell_explorer_api.routes import datasets as routes

    async def add_facts():
        async with AsyncSession(seeded_app.state.db_engine) as s:
            row = (await s.exec(select(DatasetStoreMetadata).where(
                DatasetStoreMetadata.n_obs == 12))).first()
            row.value_facts = {"cell_type": {"values": ["SECRET-VALUE"]}}
            row.uns_facts = {"schema_version": "SECRET-UNS"}
            s.add(row)
            await s.commit()

    asyncio.run(add_facts())
    client = TestClient(seeded_app)
    before = client.get("/api/datasets").json()

    seen = []
    original = routes._dataset_to_response

    def spy(dataset, store, datasource, metadata, *args, **kwargs):
        if metadata is not None:
            seen.append(inspect(metadata).unloaded)
        return original(dataset, store, datasource, metadata, *args, **kwargs)

    monkeypatch.setattr(routes, "_dataset_to_response", spy)
    listing = client.get("/api/datasets")
    single = client.get("/api/datasets/harvested")
    assert listing.json() == before
    assert single.status_code == 200
    assert seen and all({"value_facts", "uns_facts"} <= unloaded for unloaded in seen)
    assert "SECRET" not in listing.text + single.text
