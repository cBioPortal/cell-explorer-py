"""Public collection endpoints and their derived visibility."""

from datetime import datetime, timezone

import pytest
import pytest_asyncio
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import create_async_engine
from sqlmodel import SQLModel
from sqlmodel.ext.asyncio.session import AsyncSession

from cell_explorer_api.auth.models import User
from cell_explorer_api.auth.optional import optional_auth
from cell_explorer_api.config import Settings
from cell_explorer_api.db.models import (
    Collection,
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
    """One public collection, one entirely private collection."""
    engine = create_async_engine("sqlite+aiosqlite://")
    async with engine.begin() as conn:
        await conn.run_sync(SQLModel.metadata.create_all)
    async with AsyncSession(engine) as session:
        ds = Datasource(
            name="CDN", type=DatasourceType.S3_CLOUDFRONT, base_url="https://cdn.example.com"
        )
        open_c = Collection(
            name="Open Study",
            slug="open-study",
            description="Anyone may read this",
            publication_url="https://example.org/paper",
            publication_citation="Author et al. 2025",
        )
        shut_c = Collection(name="Gated Study", slug="gated-study")
        session.add_all([ds, open_c, shut_c])
        seed_filters(session)
        await session.commit()
        for obj in (ds, open_c, shut_c):
            await session.refresh(obj)

        await make_dataset(session, datasource=ds, collection_id=open_c.id, name="Public A",
                           slug="public-a", path="a.zarr", is_public=True, metadata=dict(
            n_obs=12, n_vars=5, zarr_version=3,
            obsm_keys=["X_umap"], obs_columns=["cell_type"], var_columns=["feature_name"],
            layers=["counts"], x_dtype="float32", x_encoding="array",
            fetched_at=_utcnow(), status="ok",
        ))
        await make_dataset(session, datasource=ds, collection_id=open_c.id, name="Private B",
                           slug="private-b", path="b.zarr", is_public=False,
                           required_roles=["secret-role"])
        await make_dataset(session, datasource=ds, collection_id=shut_c.id, name="Private C",
                           slug="private-c", path="c.zarr", is_public=False,
                           required_roles=["secret-role"])
        await make_dataset(session, datasource=ds, name="Ungrouped", slug="ungrouped",
                           path="d.zarr", is_public=True)
        await session.commit()
    app.state.db_engine = engine
    return app


def test_anonymous_sees_only_collections_with_accessible_datasets(seeded_app):
    client = TestClient(seeded_app)
    body = client.get("/api/collections").json()
    slugs = [c["slug"] for c in body["collections"]]
    assert slugs == ["open-study"], "a collection with no accessible datasets must be hidden"


def test_dataset_count_reflects_only_accessible_datasets(seeded_app):
    client = TestClient(seeded_app)
    body = client.get("/api/collections").json()
    assert body["collections"][0]["dataset_count"] == 1


def test_collection_detail_returns_metadata_and_accessible_datasets(seeded_app):
    client = TestClient(seeded_app)
    body = client.get("/api/collections/open-study").json()
    assert body["name"] == "Open Study"
    assert body["publication_url"] == "https://example.org/paper"
    assert body["publication_citation"] == "Author et al. 2025"
    assert [d["slug"] for d in body["datasets"]] == ["public-a"]


def test_collection_detail_carries_dataset_metadata(seeded_app):
    client = TestClient(seeded_app)
    body = client.get("/api/collections/open-study").json()
    dataset = next(d for d in body["datasets"] if d["slug"] == "public-a")
    assert dataset["metadata"] is not None, (
        "the collection page renders the same table as the catalogue and needs the same counts"
    )
    assert dataset["metadata"]["n_obs"] == 12, (
        "the collection page renders the same table as the catalogue and needs the same counts"
    )


def _collection_facets(app):
    body = TestClient(app).get("/api/collections/open-study").json()
    dataset = next(d for d in body["datasets"] if d["slug"] == "public-a")
    return {c["name"]: c["facet"] for c in dataset["metadata"]["obs_columns"]}


def test_collection_datasets_follow_the_filters_table(seeded_app, edit_filter):
    assert _collection_facets(seeded_app)["cell_type"] == "cell_type"
    edit_filter(seeded_app.state.db_engine, "cell_type", enabled=False)
    assert _collection_facets(seeded_app)["cell_type"] is None


def test_fully_gated_collection_is_404_not_403(seeded_app):
    client = TestClient(seeded_app)
    response = client.get("/api/collections/gated-study")
    assert response.status_code == 404, "403 would confirm the collection exists"


def test_unknown_slug_is_404(seeded_app):
    client = TestClient(seeded_app)
    assert client.get("/api/collections/no-such-thing").status_code == 404


def test_authenticated_with_role_sees_previously_gated_collection(seeded_app):
    """The other half of derived visibility: revealed once the role matches."""
    seeded_app.dependency_overrides[optional_auth] = lambda: User(
        sub="user-1", roles=["secret-role"]
    )
    try:
        client = TestClient(seeded_app)
        body = client.get("/api/collections").json()
        slugs = [c["slug"] for c in body["collections"]]
        assert "gated-study" in slugs

        response = client.get("/api/collections/gated-study")
        assert response.status_code == 200
        assert [d["slug"] for d in response.json()["datasets"]] == ["private-c"]
    finally:
        seeded_app.dependency_overrides.pop(optional_auth, None)


def test_authenticated_with_role_expands_dataset_count_and_datasets(seeded_app):
    """A mixed collection gains its role-gated dataset once the caller qualifies."""
    seeded_app.dependency_overrides[optional_auth] = lambda: User(
        sub="user-1", roles=["secret-role"]
    )
    try:
        client = TestClient(seeded_app)
        body = client.get("/api/collections").json()
        open_summary = next(c for c in body["collections"] if c["slug"] == "open-study")
        assert open_summary["dataset_count"] == 2

        detail = client.get("/api/collections/open-study").json()
        assert sorted(d["slug"] for d in detail["datasets"]) == ["private-b", "public-a"]
    finally:
        seeded_app.dependency_overrides.pop(optional_auth, None)


LICENSED = {
    "license_name": "CC BY 4.0",
    "license_url": "https://creativecommons.org/licenses/by/4.0/",
    "source_url": "https://doi.org/10.5281/zenodo.17878122",
    "attribution_note": "Converted from h5ad to zarr; no other changes.",
}


@pytest_asyncio.fixture()
async def attributed_app(app):
    """One public collection with attribution, one public collection without."""
    engine = create_async_engine("sqlite+aiosqlite://")
    async with engine.begin() as conn:
        await conn.run_sync(SQLModel.metadata.create_all)
    async with AsyncSession(engine) as session:
        ds = Datasource(name="CDN", type=DatasourceType.S3_CLOUDFRONT, base_url="https://cdn.example.com")
        licensed = Collection(name="CRC Atlas", slug="crc-atlas", **LICENSED)
        plain = Collection(name="Plain Study", slug="plain-study")
        session.add_all([ds, licensed, plain])
        await session.commit()
        for obj in (ds, licensed, plain):
            await session.refresh(obj)
        await make_dataset(session, datasource=ds, collection_id=licensed.id, name="Core",
                           slug="crc-core", path="crc.zarr", is_public=True)
        await make_dataset(session, datasource=ds, collection_id=plain.id, name="Plain",
                           slug="plain-ds", path="p.zarr", is_public=True)
        await session.commit()
    app.state.db_engine = engine
    return app


def test_collection_list_includes_attribution(attributed_app):
    client = TestClient(attributed_app)
    listed = {c["slug"]: c for c in client.get("/api/collections").json()["collections"]}
    for key, value in LICENSED.items():
        assert listed["crc-atlas"][key] == value
        assert listed["plain-study"][key] is None


def test_collection_detail_includes_attribution(attributed_app):
    client = TestClient(attributed_app)
    detail = client.get("/api/collections/crc-atlas").json()
    for key, value in LICENSED.items():
        assert detail[key] == value
    # datasets inside the detail carry the same collection attribution
    assert detail["datasets"][0]["collection"]["license_name"] == "CC BY 4.0"


def test_dataset_ref_for_unattributed_collection_has_null_attribution(attributed_app):
    client = TestClient(attributed_app)
    ref = client.get("/api/datasets/plain-ds").json()["collection"]
    assert ref == {
        "slug": "plain-study",
        "name": "Plain Study",
        **dict.fromkeys(["publication_citation", "publication_url", *LICENSED], None),
    }


def test_collection_detail_does_not_load_value_facts(seeded_app, monkeypatch):
    """Value facts can be large and collections never use them: the query defers them."""
    import asyncio

    from sqlalchemy import inspect
    from sqlmodel import select

    from cell_explorer_api.db.models import DatasetStoreMetadata
    from cell_explorer_api.routes import collections as routes

    async def add_facts():
        async with AsyncSession(seeded_app.state.db_engine) as s:
            row = (await s.exec(select(DatasetStoreMetadata))).one()
            row.value_facts = {"cell_type": {"values": ["SECRET-VALUE"]}}
            row.uns_facts = {"schema_version": "SECRET-UNS"}
            s.add(row)
            await s.commit()

    asyncio.run(add_facts())
    seen = []
    original = routes._dataset_to_response

    def spy(dataset, store, datasource, metadata, *args, **kwargs):
        if metadata is not None:
            seen.append(inspect(metadata).unloaded)
        return original(dataset, store, datasource, metadata, *args, **kwargs)

    monkeypatch.setattr(routes, "_dataset_to_response", spy)
    res = TestClient(seeded_app).get("/api/collections/open-study")
    assert res.status_code == 200, res.text
    assert seen and all({"value_facts", "uns_facts"} <= unloaded for unloaded in seen)
