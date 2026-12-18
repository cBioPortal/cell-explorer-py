"""Admin metadata refresh endpoints: single-dataset and bulk refresh.

Async, driven with `httpx.AsyncClient` + `ASGITransport`, pinned to the same
session-scoped event loop as the `zarr_server` fixture — see
test_admin_dataset_metadata.py's module docstring for why a plain sync
`fastapi.testclient.TestClient` does not work here: fsspec caches its async
filesystem instances process-globally, and a sync `TestClient` opens a fresh
event loop per request when not used as a context manager, so a later call
against the same cached filesystem instance dies with "Event loop is closed".
"""

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlmodel import SQLModel, select
from sqlmodel.ext.asyncio.session import AsyncSession

from log_events import log_events
from cell_explorer_api.config import Settings
from cell_explorer_api.db import create_engine
from cell_explorer_api.db.models import (
    Dataset,
    DatasetStoreMetadata,
    DatasetValueMap,
    DatasetValueMapHistory,
    Datasource,
    DatasourceType,
)
from cell_explorer_api.main import create_app
from cell_explorer_api.services import metadata_harvest
from cell_explorer_api.services.dataset_stores import get_active_store
from factories import make_dataset, seed_reference_releases

pytestmark = pytest.mark.asyncio(loop_scope="session")

API_KEY = "test-admin-key"
AUTH_HEADER = {"Authorization": f"Bearer {API_KEY}"}


@pytest.fixture()
def app():
    return create_app(Settings(database_url="sqlite+aiosqlite://", admin_api_key=API_KEY))


@pytest_asyncio.fixture(loop_scope="session")
async def seeded_app(app, zarr_server):
    """Two datasets: one readable, one pointing nowhere. Neither harvested yet."""
    engine = create_engine("sqlite+aiosqlite://")
    async with engine.begin() as conn:
        await conn.run_sync(SQLModel.metadata.create_all)
    # expire_on_commit=False: without it, accessing attributes after commit()
    # below triggers an implicit lazy-load refresh, which raises MissingGreenlet
    # under the async driver (see test_metadata_harvest.py's _engine_with_dataset
    # for the same pattern in this codebase).
    async with AsyncSession(engine, expire_on_commit=False) as session:
        ds = Datasource(
            name="Fixture server",
            type=DatasourceType.S3_CLOUDFRONT,
            base_url=zarr_server,
        )
        session.add(ds)
        await session.flush()
        await make_dataset(
            session,
            datasource=ds,
            name="Good",
            slug="good",
            path="tiny_v3.zarr",
            is_public=True,
        )
        await make_dataset(
            session,
            datasource=ds,
            name="Broken",
            slug="broken",
            path="does_not_exist.zarr",
            is_public=True,
        )
        await session.commit()
    app.state.db_engine = engine
    return app


async def test_refresh_single_dataset(seeded_app):
    async with AsyncClient(transport=ASGITransport(app=seeded_app), base_url="http://test") as client:
        res = await client.post("/api/admin/datasets/good/metadata/refresh", headers=AUTH_HEADER)
    assert res.status_code == 200
    assert res.json()["metadata"]["n_obs"] == 12


async def test_refresh_single_unknown_slug_returns_404(seeded_app):
    async with AsyncClient(transport=ASGITransport(app=seeded_app), base_url="http://test") as client:
        res = await client.post("/api/admin/datasets/nope/metadata/refresh", headers=AUTH_HEADER)
    assert res.status_code == 404


async def test_refresh_single_records_error_without_failing(seeded_app):
    async with AsyncClient(transport=ASGITransport(app=seeded_app), base_url="http://test") as client:
        res = await client.post("/api/admin/datasets/broken/metadata/refresh", headers=AUTH_HEADER)
    assert res.status_code == 200, "a failed harvest must not fail the request"
    assert res.json()["metadata"]["status"] == "error"


async def test_bulk_refresh_reports_each_dataset(seeded_app):
    async with AsyncClient(transport=ASGITransport(app=seeded_app), base_url="http://test") as client:
        res = await client.post(
            "/api/admin/datasets/metadata/refresh",
            json={"only_stale": False},
            headers=AUTH_HEADER,
        )
    assert res.status_code == 200
    body = res.json()
    assert body["refreshed"] == 2
    by_slug = {r["slug"]: r for r in body["results"]}
    assert by_slug["good"]["status"] == "ok"
    assert by_slug["broken"]["status"] == "error"
    assert by_slug["broken"]["error"]


async def test_bulk_refresh_only_stale_skips_fresh(seeded_app):
    async with AsyncClient(transport=ASGITransport(app=seeded_app), base_url="http://test") as client:
        await client.post("/api/admin/datasets/good/metadata/refresh", headers=AUTH_HEADER)

        res = await client.post(
            "/api/admin/datasets/metadata/refresh",
            json={"only_stale": True},
            headers=AUTH_HEADER,
        )
    assert res.status_code == 200
    slugs = {r["slug"] for r in res.json()["results"]}
    assert "good" not in slugs, "a just-harvested dataset is not stale"
    assert "broken" in slugs, "never-succeeded datasets are always stale"


async def test_bulk_refresh_only_stale_includes_never_succeeded(seeded_app):
    """A row that exists but has only ever failed (fetched_at=None) must still
    be treated as stale.

    Seeds a DatasetStoreMetadata row directly (bypassing the refresh endpoint, so
    the row exists without ever having a successful harvest) with
    status="error" and fetched_at=None. This closes a gap a simplified
    predicate like `fresh = metadata is not None` would sail through: a
    dataset that has only ever failed would be permanently classified
    "fresh" and skipped by every future only_stale=True call — exactly the
    dataset a nightly cron most needs to retry.
    """
    engine = seeded_app.state.db_engine
    async with AsyncSession(engine, expire_on_commit=False) as session:
        result = await session.exec(select(Dataset).where(Dataset.slug == "broken"))
        broken = result.one()
        store = await get_active_store(session, broken.id)
        session.add(
            DatasetStoreMetadata(
                store_id=store.id,
                status="error",
                error="previous failure",
                fetched_at=None,
            )
        )
        await session.commit()

    async with AsyncClient(transport=ASGITransport(app=seeded_app), base_url="http://test") as client:
        res = await client.post(
            "/api/admin/datasets/metadata/refresh",
            json={"only_stale": True},
            headers=AUTH_HEADER,
        )
    assert res.status_code == 200
    slugs = {r["slug"] for r in res.json()["results"]}
    assert "broken" in slugs, "a row that has only ever failed must still be stale"


async def test_refresh_requires_admin_auth(seeded_app):
    # This app's require_admin dependency raises 403 (not 401) for a missing
    # Authorization header — see auth/admin.py and
    # test_admin_routes.py::test_admin_requires_auth for the same contract.
    async with AsyncClient(transport=ASGITransport(app=seeded_app), base_url="http://test") as client:
        res = await client.post("/api/admin/datasets/good/metadata/refresh")
    assert res.status_code == 403


async def test_harvest_result_logged(seeded_app, caplog):
    import logging

    with caplog.at_level(logging.INFO):
        async with AsyncClient(transport=ASGITransport(app=seeded_app), base_url="http://test") as client:
            for slug in ("good", "broken"):
                r = await client.post(f"/api/admin/datasets/{slug}/metadata/refresh", headers=AUTH_HEADER)
                assert r.status_code == 200, r.text

    ok = [e for e in log_events(caplog) if e["event"] == "harvest.ok"]
    failed = [e for e in log_events(caplog) if e["event"] == "harvest.failed"]
    assert [e["ds"] for e in ok] == ["good"]
    assert [e["store"] for e in ok] == ["tiny_v3.zarr"]
    assert [e["store"] for e in failed] == ["does_not_exist.zarr"]
    assert isinstance(ok[0]["ms"], int)
    assert ok[0]["level"] == "info"
    assert [e["ds"] for e in failed] == ["broken"]
    assert failed[0]["level"] == "warning"
    assert failed[0]["error"]


# --- automatic value map suggestions after a harvest ---


@pytest_asyncio.fixture(loop_scope="session")
async def suggest_app(zarr_server, seed_filters):
    """One readable dataset with the schema fields and reference releases seeded."""
    app = create_app(Settings(database_url="sqlite+aiosqlite://", admin_api_key=API_KEY))
    engine = create_engine("sqlite+aiosqlite://")
    async with engine.begin() as conn:
        await conn.run_sync(SQLModel.metadata.create_all)
    async with AsyncSession(engine, expire_on_commit=False) as session:
        ds = Datasource(name="Fixture", type=DatasourceType.S3_CLOUDFRONT, base_url=zarr_server)
        session.add(ds)
        seed_filters(session)
        await seed_reference_releases(session)
        await session.flush()
        await make_dataset(session, datasource=ds, slug="vf", path="value_facts_v3.zarr",
                           is_public=True)
        await session.commit()
    app.state.db_engine = engine
    yield app
    await engine.dispose()


async def _refresh_vf(app):
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        res = await client.post("/api/admin/datasets/vf/metadata/refresh", headers=AUTH_HEADER)
    assert res.status_code == 200, res.text
    return res.json()


async def _all(app, model):
    async with AsyncSession(app.state.db_engine) as s:
        return (await s.exec(select(model).execution_options(populate_existing=True))).all()


async def test_refresh_suggests_for_unmapped_fields(suggest_app):
    body = await _refresh_vf(suggest_app)
    assert body["metadata"]["status"] == "ok"
    rows = await _all(suggest_app, DatasetValueMap)
    cell_type = {r.source_value: r for r in rows if r.field_key == "cell_type"}
    assert set(cell_type) == {"T", "B", "NK"}
    assert {r.status for r in rows} == {"suggested"}
    assert {r.updated_by for r in rows} == {"system"}
    history = await _all(suggest_app, DatasetValueMapHistory)
    assert {h.action for h in history} == {"suggest"}
    assert len({h.batch_id for h in history}) == 1, "one batch for the whole harvest"


async def test_refresh_skips_fields_that_already_have_entries(suggest_app):
    await _refresh_vf(suggest_app)
    async with AsyncSession(suggest_app.state.db_engine) as s:
        confirmed = (await s.exec(select(DatasetValueMap).where(
            DatasetValueMap.field_key == "cell_type", DatasetValueMap.source_value == "T"))).one()
        confirmed.status = "confirmed"
        s.add(confirmed)
        dropped = (await s.exec(select(DatasetValueMap).where(
            DatasetValueMap.field_key == "cell_type", DatasetValueMap.source_value == "B"))).one()
        await s.delete(dropped)
        await s.commit()
    before = len(await _all(suggest_app, DatasetValueMapHistory))
    await _refresh_vf(suggest_app)
    values = {r.source_value for r in await _all(suggest_app, DatasetValueMap)
              if r.field_key == "cell_type"}
    assert values == {"T", "NK"}, "a field with entries is left alone, even for values it lacks"
    assert len(await _all(suggest_app, DatasetValueMapHistory)) == before


async def test_harvest_ok_when_suggesting_fails(suggest_app, monkeypatch, caplog):
    async def boom(*args, **kwargs):
        raise RuntimeError("suggest exploded")

    monkeypatch.setattr(metadata_harvest, "apply_suggestions", boom)
    body = await _refresh_vf(suggest_app)
    events = log_events(caplog)
    assert body["metadata"]["status"] == "ok"
    assert body["metadata"]["n_obs"] == 120
    assert any(e["event"] == "value_map.auto_suggest_failed" for e in events)
    assert await _all(suggest_app, DatasetValueMap) == []


async def test_partial_suggestions_roll_back_but_harvest_is_kept(suggest_app, monkeypatch):
    real = metadata_harvest.apply_suggestions

    async def write_one_then_fail(db, dataset_id, field_key, values, id_pairs, **kwargs):
        if field_key == "cell_type":
            db.add(DatasetValueMap(
                dataset_id=dataset_id, field_key=field_key, source_value="T", target="CL:0000084",
                status="suggested", updated_by="system"))
            await db.flush()
            raise RuntimeError("fails after a flush")
        return await real(db, dataset_id, field_key, values, id_pairs, **kwargs)

    monkeypatch.setattr(metadata_harvest, "apply_suggestions", write_one_then_fail)
    body = await _refresh_vf(suggest_app)
    assert body["metadata"]["status"] == "ok"
    assert await _all(suggest_app, DatasetValueMap) == [], "no partial suggestion rows"
    assert await _all(suggest_app, DatasetValueMapHistory) == []
    (stored,) = await _all(suggest_app, DatasetStoreMetadata)
    assert stored.status == "ok" and stored.n_obs == 120


async def _bind_organism(app):
    from cell_explorer_api.db.models import DatasetFieldBinding

    async with AsyncSession(app.state.db_engine) as s:
        dataset = (await s.exec(select(Dataset).where(Dataset.slug == "vf"))).one()
        store = await get_active_store(s, dataset.id)
        s.add(DatasetFieldBinding(
            store_id=store.id, field_key="organism", source_column=None, constant="Homo sapiens"))
        await s.commit()


async def test_refresh_with_organism_bound_suggests_every_field(suggest_app):
    await _bind_organism(suggest_app)
    await _refresh_vf(suggest_app)
    rows = await _all(suggest_app, DatasetValueMap)
    by_field = {}
    for r in rows:
        by_field.setdefault(r.field_key, {})[r.source_value] = r.target
    assert by_field["organism"] == {"Homo sapiens": "NCBITaxon:9606"}
    assert set(by_field["cell_type"]) == {"T", "B", "NK"}
    assert len({h.batch_id for h in await _all(suggest_app, DatasetValueMapHistory)}) == 1


async def test_one_field_failing_keeps_the_others(suggest_app, monkeypatch, caplog):
    await _bind_organism(suggest_app)
    real = metadata_harvest.apply_suggestions

    async def cell_type_fails(db, dataset_id, field_key, values, id_pairs, **kwargs):
        if field_key == "cell_type":
            raise RuntimeError("cell_type exploded")
        return await real(db, dataset_id, field_key, values, id_pairs, **kwargs)

    monkeypatch.setattr(metadata_harvest, "apply_suggestions", cell_type_fails)
    await _refresh_vf(suggest_app)
    rows = await _all(suggest_app, DatasetValueMap)
    assert {(r.field_key, r.source_value) for r in rows} == {("organism", "Homo sapiens")}
    failed = [e for e in log_events(caplog) if e["event"] == "value_map.auto_suggest_failed"]
    assert [e["field"] for e in failed] == ["cell_type"]
    assert "cell_type exploded" in failed[0]["exception"], "logged with the traceback"


# --- suggestions follow the active store, not a candidate ---


@pytest.fixture()
def copy_path(zarr_fixtures):
    """An explorable copy of the value facts store (it gains a UMAP), for a candidate store of `vf`."""
    import shutil

    import zarr

    name = "value_facts_copy_v3.zarr"
    if not (zarr_fixtures / name).exists():
        shutil.copytree(zarr_fixtures / "value_facts_v3.zarr", zarr_fixtures / name)
        root = zarr.open_group(str(zarr_fixtures / name), mode="r+")
        umap = root["obsm"].create_array("X_umap", shape=(120, 2), dtype="float32")
        umap.attrs.update({"encoding-type": "array", "encoding-version": "0.2.0"})
        zarr.consolidate_metadata(str(zarr_fixtures / name))
    return name


async def test_candidate_store_harvest_suggests_nothing_until_activated(suggest_app, copy_path):
    async with AsyncSession(suggest_app.state.db_engine) as s:
        datasource_id = (await s.exec(select(Datasource.id))).one()
    async with AsyncClient(transport=ASGITransport(app=suggest_app), base_url="http://test",
                           headers=AUTH_HEADER) as client:
        res = await client.post("/api/admin/datasets/vf/stores",
                                json={"datasource_id": str(datasource_id), "path": copy_path})
        assert res.status_code == 201, res.text
        store_id = res.json()["id"]
        assert res.json()["metadata"]["status"] == "ok"
        assert await _all(suggest_app, DatasetValueMap) == [], "a candidate's values are not the dataset's"
        res = await client.post(f"/api/admin/datasets/vf/stores/{store_id}/refresh")
        assert res.status_code == 200, res.text
        assert await _all(suggest_app, DatasetValueMap) == []

        res = await client.post(f"/api/admin/datasets/vf/stores/{store_id}/activate")
        assert res.status_code == 200, res.text
    rows = await _all(suggest_app, DatasetValueMap)
    assert {r.source_value for r in rows if r.field_key == "cell_type"} == {"T", "B", "NK"}
    assert {r.updated_by for r in rows} == {"system"}


async def test_path_switch_suggests_for_the_new_active_store(suggest_app, copy_path):
    async with AsyncClient(transport=ASGITransport(app=suggest_app), base_url="http://test",
                           headers=AUTH_HEADER) as client:
        res = await client.put("/api/admin/datasets/vf", json={"path": copy_path})
        assert res.status_code == 200, res.text
        assert res.json()["path"] == copy_path
    rows = await _all(suggest_app, DatasetValueMap)
    assert {r.source_value for r in rows if r.field_key == "cell_type"} == {"T", "B", "NK"}
