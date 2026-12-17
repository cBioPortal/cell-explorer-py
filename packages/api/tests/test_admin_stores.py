"""Admin dataset-store endpoints and the Explorable gate.

Async, session-scoped loop: see test_admin_dataset_metadata.py for why.
"""

import sqlite3
import uuid
from contextlib import asynccontextmanager

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlmodel import SQLModel, select
from sqlmodel.ext.asyncio.session import AsyncSession

from cell_explorer_api.config import Settings
from cell_explorer_api.db import create_engine
from cell_explorer_api.db.models import (
    Dataset, DatasetStore, DatasetStoreMetadata, Datasource, DatasourceType,
)
from cell_explorer_api.main import create_app

# See test_metadata_harvest.py / test_store_metadata.py for why this marker is
# required: zarr_server is a session-scoped async fixture, but the root
# pyproject.toml defaults async test loops to function scope.
pytestmark = pytest.mark.asyncio(loop_scope="session")

API_KEY = "test-admin-key"
AUTH_HEADER = {"Authorization": f"Bearer {API_KEY}"}


@pytest.fixture()
def app():
    return create_app(Settings(database_url="sqlite+aiosqlite://", admin_api_key=API_KEY))


@pytest_asyncio.fixture(loop_scope="session")
async def app_with_datasource(app, zarr_server):
    """App whose only datasource points at the fixture server."""
    engine = create_engine("sqlite+aiosqlite://")
    async with engine.begin() as conn:
        await conn.run_sync(SQLModel.metadata.create_all)
    # expire_on_commit=False: without it, accessing ds.id after commit() below
    # triggers an implicit lazy-load refresh, which raises MissingGreenlet
    # under the async driver (see test_metadata_harvest.py's _engine_with_dataset
    # for the same pattern in this codebase).
    async with AsyncSession(engine, expire_on_commit=False) as session:
        ds = Datasource(
            name="Fixture server",
            type=DatasourceType.S3_CLOUDFRONT,
            base_url=zarr_server,
        )
        session.add(ds)
        await session.commit()
        datasource_id = str(ds.id)
    app.state.db_engine = engine
    return app, datasource_id


def _payload(datasource_id: str, path: str, slug: str = "tiny") -> dict:
    return {
        "datasource_id": datasource_id,
        "name": "Tiny",
        "slug": slug,
        "path": path,
        "is_public": True,
    }


@asynccontextmanager
async def _client_with_dataset(app, datasource_id, path="tiny_v3.zarr"):
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        res = await client.post(
            "/api/admin/datasets", json=_payload(datasource_id, path), headers=AUTH_HEADER
        )
        assert res.status_code == 201, res.text
        yield client


async def _updated_at(app):
    async with AsyncSession(app.state.db_engine) as session:
        return (await session.exec(select(Dataset))).one().updated_at


async def _add_store(client, datasource_id, path, **extra):
    return await client.post(
        "/api/admin/datasets/tiny/stores",
        json={"datasource_id": datasource_id, "path": path, **extra},
        headers=AUTH_HEADER,
    )


async def test_add_store_is_inactive_and_harvested(app_with_datasource):
    app, ds = app_with_datasource
    async with _client_with_dataset(app, ds) as client:
        res = await _add_store(client, ds, "tiny_v2.zarr", label="v2 copy")
        assert res.status_code == 201, res.text
        body = res.json()
        assert body["is_active"] is False
        assert body["label"] == "v2 copy"
        assert body["metadata"]["status"] == "ok"
        assert body["metadata"]["n_obs"] == 12
        assert body["explorable_problems"] == []

        listing = await client.get("/api/admin/datasets/tiny/stores", headers=AUTH_HEADER)
    stores = listing.json()["stores"]
    assert [s["path"] for s in stores] == ["tiny_v3.zarr", "tiny_v2.zarr"], "active first"


@pytest_asyncio.fixture(loop_scope="session")
async def file_app(zarr_server, tmp_path):
    """Like app_with_datasource, on a SQLite file another connection can read."""
    db_file = tmp_path / "catalog.db"
    url = f"sqlite+aiosqlite:///{db_file}"
    app = create_app(Settings(database_url=url, admin_api_key=API_KEY))
    engine = create_engine(url)
    async with engine.begin() as conn:
        await conn.run_sync(SQLModel.metadata.create_all)
    async with AsyncSession(engine, expire_on_commit=False) as session:
        ds = Datasource(name="Fixture server", type=DatasourceType.S3_CLOUDFRONT, base_url=zarr_server)
        session.add(ds)
        await session.commit()
        datasource_id = str(ds.id)
    app.state.db_engine = engine
    yield app, datasource_id, db_file
    await engine.dispose()


async def test_new_store_committed_before_harvest(file_app, monkeypatch):
    """The SQLite write lock must not be held across the network harvest."""
    app, ds, db_file = file_app
    from cell_explorer_api.services.metadata_harvest import harvest_and_store

    committed: dict[str, int] = {}

    async def spy(db, dataset, store, datasource):
        con = sqlite3.connect(db_file, timeout=0)
        try:
            (committed[store.path],) = con.execute(
                "SELECT COUNT(*) FROM dataset_stores WHERE path = ?", (store.path,)
            ).fetchone()
        finally:
            con.close()
        return await harvest_and_store(db, dataset, store, datasource)

    monkeypatch.setattr("cell_explorer_api.routes.admin_stores.harvest_and_store", spy)
    monkeypatch.setattr("cell_explorer_api.routes.admin.harvest_and_store", spy)
    async with _client_with_dataset(app, ds) as client:
        added = await _add_store(client, ds, "tiny_v2.zarr")
        switched = await client.put(
            "/api/admin/datasets/tiny", json={"path": "chat_obs_v3.zarr"}, headers=AUTH_HEADER
        )
    assert added.status_code == 201, added.text
    assert switched.status_code == 409, "refused, but the store stays registered"
    assert (committed["tiny_v2.zarr"], committed["chat_obs_v3.zarr"]) == (1, 1)


async def test_add_store_duplicate_location_409(app_with_datasource):
    app, ds = app_with_datasource
    async with _client_with_dataset(app, ds) as client:
        res = await _add_store(client, ds, "tiny_v3.zarr")
    assert res.status_code == 409


async def test_add_store_unknown_datasource_422(app_with_datasource):
    app, ds = app_with_datasource
    async with _client_with_dataset(app, ds) as client:
        res = await _add_store(client, str(uuid.uuid4()), "tiny_v2.zarr")
    assert res.status_code == 422


async def test_activate_refused_when_not_explorable(app_with_datasource):
    app, ds = app_with_datasource
    async with _client_with_dataset(app, ds) as client:
        store = (await _add_store(client, ds, "chat_obs_v3.zarr")).json()
        assert store["explorable_problems"] == ["no 2-D embedding in obsm"]
        res = await client.post(
            f"/api/admin/datasets/tiny/stores/{store['id']}/activate", headers=AUTH_HEADER
        )
        assert res.status_code == 409
        assert res.json()["detail"] == {
            "message": "Store is not explorable",
            "problems": ["no 2-D embedding in obsm"],
        }
        dataset = await client.get("/api/admin/datasets", headers=AUTH_HEADER)
    assert dataset.json()["datasets"][0]["path"] == "tiny_v3.zarr"


async def test_activate_switches_dataset_url(app_with_datasource):
    app, ds = app_with_datasource
    async with _client_with_dataset(app, ds) as client:
        store = (await _add_store(client, ds, "tiny_v2.zarr")).json()
        before = await _updated_at(app)
        res = await client.post(
            f"/api/admin/datasets/tiny/stores/{store['id']}/activate", headers=AUTH_HEADER
        )
        assert res.status_code == 200, res.text
        assert res.json()["path"] == "tiny_v2.zarr"
        after = (await client.get("/api/datasets/tiny")).json()
    assert after["url"].endswith("tiny_v2.zarr")
    assert await _updated_at(app) > before


async def test_activate_concurrent_activation_409(app_with_datasource, monkeypatch):
    """Postgres's one-active index refuses a second concurrent switch."""
    from sqlalchemy.exc import IntegrityError

    async def collide(db, dataset, store):
        raise IntegrityError("UPDATE dataset_stores ...", {}, Exception("uq_dataset_stores_one_active"))

    app, ds = app_with_datasource
    async with _client_with_dataset(app, ds) as client:
        store = (await _add_store(client, ds, "tiny_v2.zarr")).json()
        monkeypatch.setattr("cell_explorer_api.routes.admin_stores.activate_store", collide)
        res = await client.post(
            f"/api/admin/datasets/tiny/stores/{store['id']}/activate", headers=AUTH_HEADER
        )
        monkeypatch.undo()
        listing = await client.get("/api/admin/datasets/tiny/stores", headers=AUTH_HEADER)
    assert res.status_code == 409
    assert res.json()["detail"] == "another activation is in progress"
    assert [(s["path"], s["is_active"]) for s in listing.json()["stores"]] == [
        ("tiny_v3.zarr", True),
        ("tiny_v2.zarr", False),
    ]


async def test_activate_already_active_is_noop(app_with_datasource):
    app, ds = app_with_datasource
    async with _client_with_dataset(app, ds) as client:
        active = (await client.get("/api/admin/datasets/tiny/stores", headers=AUTH_HEADER)).json()[
            "stores"
        ][0]
        before = await _updated_at(app)
        res = await client.post(
            f"/api/admin/datasets/tiny/stores/{active['id']}/activate", headers=AUTH_HEADER
        )
    assert res.status_code == 200
    assert res.json()["path"] == "tiny_v3.zarr"
    assert await _updated_at(app) == before


async def test_refresh_store(app_with_datasource):
    app, ds = app_with_datasource
    async with _client_with_dataset(app, ds) as client:
        store = (await _add_store(client, ds, "tiny_v2.zarr")).json()
        res = await client.post(
            f"/api/admin/datasets/tiny/stores/{store['id']}/refresh", headers=AUTH_HEADER
        )
    assert res.status_code == 200
    assert res.json()["metadata"]["last_attempt_at"] > store["metadata"]["last_attempt_at"]


async def _set_store_view(app, store_id: str, view: dict) -> None:
    async with AsyncSession(app.state.db_engine) as session:
        store = await session.get(DatasetStore, uuid.UUID(store_id))
        store.default_view = view
        session.add(store)
        await session.commit()


async def test_preflight_reports_default_view_warning(app_with_datasource):
    """Preflight checks the candidate store's own default view."""
    app, ds = app_with_datasource
    async with _client_with_dataset(app, ds) as client:
        store = (await _add_store(client, ds, "tiny_v2.zarr")).json()
        await _set_store_view(app, store["id"], {"colorBy": "gene", "gene": "NOPE"})
        res = await client.get(
            f"/api/admin/datasets/tiny/stores/{store['id']}/preflight", headers=AUTH_HEADER
        )
        assert res.status_code == 200
        assert res.json()["explorable_problems"] == []
        assert any("NOPE" in w for w in res.json()["warnings"])

        await _set_store_view(app, store["id"], {"colorBy": "gene", "gene": "GENE1"})
        ok = await client.get(
            f"/api/admin/datasets/tiny/stores/{store['id']}/preflight", headers=AUTH_HEADER
        )
    assert ok.json()["warnings"] == ["default view differs from the live store's"]


async def test_preflight_warns_what_visitors_lose(app_with_datasource):
    app, ds = app_with_datasource
    async with _client_with_dataset(app, ds) as client:
        # chat_obs has no tissue columns and no obsm at all.
        store = (await _add_store(client, ds, "chat_obs_v3.zarr")).json()
        res = await client.get(
            f"/api/admin/datasets/tiny/stores/{store['id']}/preflight", headers=AUTH_HEADER
        )
    assert res.status_code == 200
    assert res.json()["warnings"] == [
        "Cell metadata columns in the live version that this version lacks: "
        "tissue, tissue_ontology_term_id, observation_joinid.",
        "Embeddings in the live version that this version lacks: X_umap.",
    ]


@pytest_asyncio.fixture(loop_scope="session")
async def app_with_fields(app_with_datasource, seed_filters):
    """app_with_datasource plus the seeded fields and the four filters."""
    app, datasource_id = app_with_datasource
    async with AsyncSession(app.state.db_engine) as session:
        seed_filters(session)
        await session.commit()
    return app, datasource_id


async def test_stores_and_preflight_follow_bindings(app_with_fields):
    app, ds = app_with_fields
    async with _client_with_dataset(app, ds) as client:
        for key, body in (
            ("cell_type", {"state": "column", "column": "observation_joinid"}),
            ("disease", {"state": "constant", "constant": "healthy"}),
        ):
            res = await client.put(
                f"/api/admin/datasets/tiny/fields/{key}", json=body, headers=AUTH_HEADER
            )
            assert res.status_code == 200, res.text
        # chat_obs has cell_type but neither tissue nor observation_joinid.
        store = (await _add_store(client, ds, "chat_obs_v3.zarr")).json()
        listing = (await client.get("/api/admin/datasets/tiny/stores", headers=AUTH_HEADER)).json()
        res = await client.get(
            f"/api/admin/datasets/tiny/stores/{store['id']}/preflight", headers=AUTH_HEADER
        )
    tags = {
        s["path"]: {c["name"]: c["facet"] for c in s["metadata"]["obs_columns"]}
        for s in listing["stores"]
    }
    assert tags["tiny_v3.zarr"]["observation_joinid"] == "cell_type"
    assert tags["tiny_v3.zarr"]["cell_type"] is None
    assert tags["tiny_v3.zarr"]["tissue"] == "tissue"
    assert tags["chat_obs_v3.zarr"]["cell_type"] is None, "the bound column is missing there"
    assert res.json()["warnings"] == [
        "The Tissue field would have no column assigned; it reads from column 'tissue' in the live version.",
        "The Cell type field would have no column assigned; it reads from column 'observation_joinid' in the live version.",
        "Cell metadata columns in the live version that this version lacks: "
        "tissue, tissue_ontology_term_id, observation_joinid.",
        "Embeddings in the live version that this version lacks: X_umap.",
    ]


async def test_delete_active_store_409(app_with_datasource):
    app, ds = app_with_datasource
    async with _client_with_dataset(app, ds) as client:
        active = (await client.get("/api/admin/datasets/tiny/stores", headers=AUTH_HEADER)).json()[
            "stores"
        ][0]
        res = await client.delete(
            f"/api/admin/datasets/tiny/stores/{active['id']}", headers=AUTH_HEADER
        )
    assert res.status_code == 409
    assert res.json()["detail"] == "Cannot delete the live store"


async def test_store_list_has_version_and_last_live_at(app_with_datasource):
    app, ds = app_with_datasource
    async with _client_with_dataset(app, ds) as client:
        await _add_store(client, ds, "tiny_v2.zarr")
        stores = (await client.get("/api/admin/datasets/tiny/stores", headers=AUTH_HEADER)).json()[
            "stores"
        ]
    live, new = stores
    assert live["version"] == 1 and live["last_live_at"] is not None
    assert new["version"] == 2 and new["last_live_at"] is None


async def test_delete_inactive_store(app_with_datasource):
    app, ds = app_with_datasource
    async with _client_with_dataset(app, ds) as client:
        store = (await _add_store(client, ds, "tiny_v2.zarr")).json()
        res = await client.delete(
            f"/api/admin/datasets/tiny/stores/{store['id']}", headers=AUTH_HEADER
        )
        listing = await client.get("/api/admin/datasets/tiny/stores", headers=AUTH_HEADER)
    assert res.status_code == 204
    assert [s["path"] for s in listing.json()["stores"]] == ["tiny_v3.zarr"]
    async with AsyncSession(app.state.db_engine) as session:
        orphans = (await session.exec(select(DatasetStoreMetadata))).all()
    assert len(orphans) == 1


async def test_store_of_another_dataset_is_404(app_with_datasource):
    app, ds = app_with_datasource
    async with _client_with_dataset(app, ds) as client:
        await client.post(
            "/api/admin/datasets",
            json=_payload(ds, "tiny_v2.zarr", slug="other"),
            headers=AUTH_HEADER,
        )
        other = (await client.get("/api/admin/datasets/other/stores", headers=AUTH_HEADER)).json()[
            "stores"
        ][0]
        base = f"/api/admin/datasets/tiny/stores/{other['id']}"
        results = [
            await client.post(f"{base}/refresh", headers=AUTH_HEADER),
            await client.get(f"{base}/preflight", headers=AUTH_HEADER),
            await client.post(f"{base}/activate", headers=AUTH_HEADER),
            await client.delete(base, headers=AUTH_HEADER),
            await client.delete(
                f"/api/admin/datasets/tiny/stores/{uuid.uuid4()}", headers=AUTH_HEADER
            ),
        ]
    assert [r.status_code for r in results] == [404] * 5


async def test_put_path_adds_and_activates_store(app_with_datasource):
    app, ds = app_with_datasource
    async with _client_with_dataset(app, ds) as client:
        res = await client.put(
            "/api/admin/datasets/tiny", json={"path": "tiny_v2.zarr"}, headers=AUTH_HEADER
        )
        assert res.status_code == 200, res.text
        assert res.json()["path"] == "tiny_v2.zarr"
        listing = await client.get("/api/admin/datasets/tiny/stores", headers=AUTH_HEADER)
    assert [(s["path"], s["is_active"]) for s in listing.json()["stores"]] == [
        ("tiny_v2.zarr", True),
        ("tiny_v3.zarr", False),
    ]


async def test_put_path_to_unexplorable_store_409(app_with_datasource):
    app, ds = app_with_datasource
    async with _client_with_dataset(app, ds) as client:
        res = await client.put(
            "/api/admin/datasets/tiny",
            json={"path": "chat_obs_v3.zarr", "name": "Renamed"},
            headers=AUTH_HEADER,
        )
        assert res.status_code == 409
        assert res.json()["detail"]["problems"] == ["no 2-D embedding in obsm"]
        listing = await client.get("/api/admin/datasets/tiny/stores", headers=AUTH_HEADER)
        dataset = await client.get("/api/admin/datasets", headers=AUTH_HEADER)
    assert [(s["path"], s["is_active"]) for s in listing.json()["stores"]] == [
        ("tiny_v3.zarr", True),
        ("chat_obs_v3.zarr", False),
    ]
    assert dataset.json()["datasets"][0]["path"] == "tiny_v3.zarr"
    assert dataset.json()["datasets"][0]["name"] == "Tiny", "a refused PUT applies nothing else"


async def test_delete_datasource_in_use_by_inactive_store(app_with_datasource):
    app, ds = app_with_datasource
    async with AsyncSession(app.state.db_engine, expire_on_commit=False) as session:
        other = Datasource(name="Other", type=DatasourceType.S3_CLOUDFRONT, base_url="http://x")
        session.add(other)
        await session.commit()
        other_id = str(other.id)
    async with _client_with_dataset(app, ds) as client:
        res = await _add_store(client, other_id, "tiny_v3.zarr")
        assert res.status_code == 201
        deleted = await client.delete(f"/api/admin/datasources/{other_id}", headers=AUTH_HEADER)
    assert deleted.status_code == 409
    assert deleted.json()["detail"] == "Datasource still has 1 store"


async def test_store_routes_require_admin(app_with_datasource):
    app, ds = app_with_datasource
    async with _client_with_dataset(app, ds) as client:
        store_id = uuid.uuid4()
        base = "/api/admin/datasets/tiny/stores"
        results = [
            await client.get(base),
            await client.post(base, json={"datasource_id": ds, "path": "x"}),
            await client.post(f"{base}/{store_id}/refresh"),
            await client.get(f"{base}/{store_id}/preflight"),
            await client.post(f"{base}/{store_id}/activate"),
            await client.delete(f"{base}/{store_id}"),
        ]
    assert [r.status_code for r in results] == [403] * 6


# --- value-map drift in the preflight ---


@pytest_asyncio.fixture(loop_scope="session")
async def drift_engine(seed_filters):
    from factories import seed_reference_releases

    engine = create_engine("sqlite+aiosqlite://")
    async with engine.begin() as conn:
        await conn.run_sync(SQLModel.metadata.create_all)
    async with AsyncSession(engine, expire_on_commit=False) as s:
        s.add(Datasource(name="Fx", type=DatasourceType.S3_CLOUDFRONT, base_url="http://x"))
        seed_filters(s)
        await seed_reference_releases(s)
        await s.commit()
    yield engine
    await engine.dispose()


async def _drift_preflight(engine, candidate_cols, *, recorded=None, entries=("T",),
                           draft_links=None):
    """Active store has cell_type {T, B}; `entries` = values with a confirmed map entry.

    Returns the preflight response for a candidate store with `candidate_cols`.
    """
    from cell_explorer_api.db.models import DatasetFieldBinding, DatasetStore, DatasetValueMap
    from factories import make_dataset
    from test_term_search import _metadata, _release

    async with AsyncSession(engine, expire_on_commit=False) as s:
        ds = (await s.exec(select(Datasource))).first()
        d = await make_dataset(
            s, datasource=ds, slug="dr", metadata=_metadata({"cell_type": {"T": 1, "B": 1}}),
            bindings={"cell_type": ("cell_type", None)},
        )
        rel = await _release(s, "CL")
        for v in entries:
            s.add(DatasetValueMap(dataset_id=d.id, field_key="cell_type", source_value=v,
                                  target="CL:1", status="confirmed", release_id=rel.id,
                                  updated_by="t"))
        cand = DatasetStore(dataset_id=d.id, datasource_id=ds.id, path="cand.zarr",
                            version=2, is_active=False)
        s.add(cand)
        await s.flush()
        s.add(DatasetStoreMetadata(store_id=cand.id, **_metadata(candidate_cols, recorded=recorded)))
        for key, (column, constant) in (draft_links or {}).items():
            s.add(DatasetFieldBinding(store_id=cand.id, field_key=key,
                                      source_column=column, constant=constant))
        await s.commit()
        store_id = cand.id
    app = create_app(Settings(database_url="sqlite+aiosqlite://", admin_api_key=API_KEY))
    app.state.db_engine = engine
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        res = await c.get(f"/api/admin/datasets/dr/stores/{store_id}/preflight",
                          headers=AUTH_HEADER)
    assert res.status_code == 200, res.text
    return res.json()


async def test_preflight_drift_new_value(drift_engine):
    body = await _drift_preflight(
        drift_engine, {"cell_type": {"T": 1, "blood": 2}}, entries=("T",))
    assert body["drift"] == [
        {"field": "cell_type", "label": "Cell type", "unmapped": 1, "orphaned": 0}]


async def test_preflight_drift_orphaned(drift_engine):
    body = await _drift_preflight(
        drift_engine, {"cell_type": {"T": 1}}, entries=("T", "B"))
    assert body["drift"] == [
        {"field": "cell_type", "label": "Cell type", "unmapped": 0, "orphaned": 1}]


async def test_preflight_drift_unrecorded(drift_engine):
    body = await _drift_preflight(
        drift_engine, {"cell_type": {"T": 1}}, recorded={})
    assert body["drift"] == [
        {"field": "cell_type", "label": "Cell type", "unmapped": None, "orphaned": None}]


async def test_preflight_no_drift(drift_engine):
    body = await _drift_preflight(
        drift_engine, {"cell_type": {"T": 1, "B": 1}}, entries=("T", "B"))
    assert body["drift"] == []


async def _bind(app, store_id, column, key="cell_type"):
    from cell_explorer_api.db.models import DatasetFieldBinding, Field

    async with AsyncSession(app.state.db_engine) as s:
        if await s.get(Field, key) is None:
            s.add(Field(key=key, label=key, kind="schema", canonical=key, suggested=[]))
            await s.flush()
        s.add(DatasetFieldBinding(store_id=uuid.UUID(str(store_id)), field_key=key, source_column=column))
        await s.commit()


async def _store_columns(app, store_id):
    from cell_explorer_api.db.models import DatasetFieldBinding

    async with AsyncSession(app.state.db_engine) as s:
        rows = (await s.exec(select(DatasetFieldBinding).where(
            DatasetFieldBinding.store_id == uuid.UUID(str(store_id))))).all()
    return sorted((r.field_key, r.source_column) for r in rows)


async def _active_id(app):
    async with AsyncSession(app.state.db_engine) as s:
        return (await s.exec(select(DatasetStore).where(DatasetStore.is_active.is_(True)))).one().id


async def test_create_store_copy_from_a_draft(app_with_datasource):
    app, ds = app_with_datasource
    async with _client_with_dataset(app, ds) as client:
        await _bind(app, await _active_id(app), "live_col")
        draft = (await _add_store(client, ds, "tiny_v2.zarr")).json()
        await _bind(app, draft["id"], "draft_col", key="tissue")
        res = await _add_store(client, ds, "tiny_v4.zarr", copy_from=draft["id"])
    assert res.status_code == 201, res.text
    assert await _store_columns(app, res.json()["id"]) == [
        ("cell_type", "live_col"), ("tissue", "draft_col")]


async def test_create_store_copy_from_another_dataset_is_422(app_with_datasource):
    app, ds = app_with_datasource
    async with _client_with_dataset(app, ds) as client:
        other = await client.post(
            "/api/admin/datasets", json=_payload(ds, "tiny_v2.zarr", slug="other"), headers=AUTH_HEADER)
        assert other.status_code == 201, other.text
        stores = (await client.get("/api/admin/datasets/other/stores", headers=AUTH_HEADER)).json()
        res = await _add_store(client, ds, "tiny_v4.zarr", copy_from=stores["stores"][0]["id"])
    assert res.status_code == 422
    assert res.json()["detail"] == "Store to copy from not found"


async def test_delete_store_removes_its_links(app_with_datasource):
    app, ds = app_with_datasource
    async with _client_with_dataset(app, ds) as client:
        live = await _active_id(app)
        await _bind(app, live, "live_col")
        draft = (await _add_store(client, ds, "tiny_v2.zarr")).json()
        assert await _store_columns(app, draft["id"]) == [("cell_type", "live_col")]
        res = await client.delete(
            f"/api/admin/datasets/tiny/stores/{draft['id']}", headers=AUTH_HEADER)
    assert res.status_code == 204
    assert await _store_columns(app, draft["id"]) == []
    assert await _store_columns(app, live) == [("cell_type", "live_col")]


async def test_put_path_keeps_the_links_and_view(app_with_datasource):
    app, ds = app_with_datasource
    async with _client_with_dataset(app, ds) as client:
        live = await _active_id(app)
        await _bind(app, live, "live_col")
        async with AsyncSession(app.state.db_engine) as s:
            store = await s.get(DatasetStore, live)
            store.default_view = {"gene": "CD3E"}
            s.add(store)
            await s.commit()
        res = await client.put(
            "/api/admin/datasets/tiny", json={"path": "tiny_v2.zarr"}, headers=AUTH_HEADER)
        assert res.status_code == 200, res.text
        new = await _active_id(app)
        assert new != live
    assert await _store_columns(app, new) == [("cell_type", "live_col")]
    async with AsyncSession(app.state.db_engine) as s:
        assert (await s.get(DatasetStore, new)).default_view == {"gene": "CD3E"}


async def _preflight(client, store_id):
    res = await client.get(
        f"/api/admin/datasets/tiny/stores/{store_id}/preflight", headers=AUTH_HEADER
    )
    assert res.status_code == 200, res.text
    return res.json()


async def test_preflight_checks_the_draft_view(app_with_datasource):
    app, ds = app_with_datasource
    async with _client_with_dataset(app, ds) as client:
        store = (await _add_store(client, ds, "tiny_v2.zarr")).json()
        await _set_store_view(app, str(await _active_id(app)), {"category": "live_only_col"})
        await _set_store_view(app, store["id"], {"category": "nope_col"})
        warnings = (await _preflight(client, store["id"]))["warnings"]
    assert "The default view's colour column, 'nope_col', does not exist in this version." in warnings
    assert not any("live_only_col" in w for w in warnings)


async def test_preflight_says_the_view_changes(app_with_datasource):
    app, ds = app_with_datasource
    async with _client_with_dataset(app, ds) as client:
        store = (await _add_store(client, ds, "tiny_v2.zarr")).json()
        await _set_store_view(app, str(await _active_id(app)), {"colorBy": "gene", "gene": "GENE1"})
        await _set_store_view(app, store["id"], {"colorBy": "gene", "gene": "GENE2"})
        differ = (await _preflight(client, store["id"]))["warnings"]
        await _set_store_view(app, store["id"], {"colorBy": "gene", "gene": "GENE1"})
        same = (await _preflight(client, store["id"]))["warnings"]
    assert "default view differs from the live store's" in differ
    assert "default view differs from the live store's" not in same


async def test_drift_uses_the_draft_links(drift_engine):
    # Active store links cell_type -> cell_type; the draft links it to `ct`,
    # whose values {T, X} give one unmapped and one orphaned (B).
    body = await _drift_preflight(
        drift_engine, {"cell_type": {"T": 1, "B": 1}, "ct": {"T": 1, "X": 1}},
        entries=("T", "B"), draft_links={"cell_type": ("ct", None)},
    )
    assert body["drift"] == [
        {"field": "cell_type", "label": "Cell type", "unmapped": 1, "orphaned": 1}]
