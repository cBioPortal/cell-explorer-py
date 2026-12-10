"""The public dataset API's metadata field."""

import pytest
import pytest_asyncio
from fastapi.testclient import TestClient
from datetime import datetime, timezone

from sqlmodel import SQLModel, select
from sqlmodel.ext.asyncio.session import AsyncSession

from cell_explorer_api.config import Settings
from cell_explorer_api.db import create_engine
from cell_explorer_api.db.models import (
    Dataset,
    DatasetMetadata,
    Datasource,
    DatasourceType,
)
from cell_explorer_api.main import create_app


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

        for slug in ("harvested", "stale", "never", "partial", "mapped"):
            session.add(Dataset(
                datasource_id=ds.id, name=slug.title(), slug=slug,
                path=f"{slug}.zarr", is_public=True,
                facet_columns=(
                    {"cell_type": "author_cell_type"} if slug == "mapped" else {}
                ),
            ))
        await session.flush()

        ids = {d.slug: d.id for d in (await session.exec(select(Dataset))).all()}
        session.add(DatasetMetadata(
            dataset_id=ids["harvested"], n_obs=12, n_vars=5, zarr_version=3,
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
        ))
        session.add(DatasetMetadata(
            dataset_id=ids["mapped"], n_obs=12, n_vars=5, zarr_version=3,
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
        ))
        session.add(DatasetMetadata(
            dataset_id=ids["stale"], n_obs=99, n_vars=7, zarr_version=2,
            fetched_at=_utcnow(),
            status="error", error="boom at https://internal.example.com",
        ))
        session.add(DatasetMetadata(
            dataset_id=ids["never"], status="error", error="never worked",
        ))
        session.add(DatasetMetadata(
            dataset_id=ids["partial"], n_obs=42, fetched_at=_utcnow(),
            status="error", error="partial write",
        ))
        session.add(Dataset(
            datasource_id=ds.id, name="No Facets", slug="no-facets",
            path="no-facets.zarr", is_public=True,
        ))
        await session.flush()
        no_facets_id = (
            await session.exec(select(Dataset).where(Dataset.slug == "no-facets"))
        ).first().id
        session.add(DatasetMetadata(
            dataset_id=no_facets_id, n_obs=8, n_vars=3, zarr_version=3,
            obsm_keys=[], obs_columns=["tissue", "n_counts"], var_columns=["feature_name"],
            layers=[], x_dtype="float32", x_encoding="array",
            fetched_at=_utcnow(), status="ok",
            obs_facets={},
        ))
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


def test_public_columns_follow_facet_columns(seeded_app):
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
