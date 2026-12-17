"""Dataset stores: the one-active invariant, the store service, and creation."""

import asyncio
import uuid

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy.exc import IntegrityError
from sqlmodel import SQLModel, select
from sqlmodel.ext.asyncio.session import AsyncSession

from cell_explorer_api.config import Settings
from cell_explorer_api.db import create_engine
from cell_explorer_api.db.models import (
    Collection,
    Dataset,
    DatasetStore,
    DatasetStoreMetadata,
    Datasource,
    DatasourceType,
    utcnow,
)
from cell_explorer_api.main import create_app
from cell_explorer_api.services.dataset_stores import (
    StoreConflict,
    activate_store,
    add_store,
    get_active_store,
)
from factories import make_dataset

pytestmark = pytest.mark.asyncio(loop_scope="session")

API_KEY = "test-admin-key"
AUTH_HEADER = {"Authorization": f"Bearer {API_KEY}"}


@pytest_asyncio.fixture(loop_scope="session")
async def engine():
    engine = create_engine("sqlite+aiosqlite://")
    async with engine.begin() as conn:
        await conn.run_sync(SQLModel.metadata.create_all)
    yield engine
    await engine.dispose()


@pytest_asyncio.fixture(loop_scope="session")
async def session(engine):
    async with AsyncSession(engine, expire_on_commit=False) as session:
        yield session


async def _dataset(session) -> Dataset:
    ds = Datasource(name="CDN", type=DatasourceType.S3_CLOUDFRONT, base_url="https://x.test")
    session.add(ds)
    await session.flush()
    # The factory's own active store sits at "<slug>.zarr", clear of the
    # a.zarr / b.zarr stores these tests add.
    return await make_dataset(session, datasource=ds, slug=f"d-{uuid.uuid4().hex[:6]}")


async def test_second_active_store_rejected(session):
    dataset = await _dataset(session)
    for version, path in ((2, "a.zarr"), (3, "b.zarr")):
        session.add(
            DatasetStore(
                dataset_id=dataset.id,
                datasource_id=dataset.datasource_id,
                path=path,
                version=version,
                is_active=True,
            )
        )
    with pytest.raises(IntegrityError):
        await session.commit()
    await session.rollback()


async def test_add_store_duplicate_location_conflict(session):
    dataset = await _dataset(session)
    await add_store(session, dataset, datasource_id=dataset.datasource_id, path="a.zarr")
    with pytest.raises(StoreConflict):
        await add_store(session, dataset, datasource_id=dataset.datasource_id, path="a.zarr")
    await session.rollback()


async def test_activate_store_switches_and_mirrors(session):
    dataset = await _dataset(session)
    a = await add_store(session, dataset, datasource_id=dataset.datasource_id, path="a.zarr")
    await activate_store(session, dataset, a)
    b = await add_store(session, dataset, datasource_id=dataset.datasource_id, path="b.zarr")
    before = dataset.updated_at
    await asyncio.sleep(0.01)
    await activate_store(session, dataset, b)
    await session.commit()
    await session.refresh(a)
    await session.refresh(b)
    await session.refresh(dataset)
    assert b.is_active and not a.is_active
    assert dataset.path == "b.zarr"
    assert dataset.updated_at > before
    assert (await get_active_store(session, dataset.id)).id == b.id


async def test_activate_store_idempotent(session):
    dataset = await _dataset(session)
    a = await add_store(session, dataset, datasource_id=dataset.datasource_id, path="a.zarr")
    await activate_store(session, dataset, a)
    b = await add_store(session, dataset, datasource_id=dataset.datasource_id, path="b.zarr")
    await activate_store(session, dataset, b)
    await activate_store(session, dataset, b)
    await session.commit()
    rows = (
        await session.exec(select(DatasetStore).where(DatasetStore.dataset_id == dataset.id))
    ).all()
    assert [r.is_active for r in rows].count(True) == 1


async def test_create_dataset_failed_harvest_still_has_active_store(zarr_server):
    app = create_app(Settings(database_url="sqlite+aiosqlite://", admin_api_key=API_KEY))
    engine = create_engine("sqlite+aiosqlite://")
    async with engine.begin() as conn:
        await conn.run_sync(SQLModel.metadata.create_all)
    async with AsyncSession(engine, expire_on_commit=False) as s:
        ds = Datasource(name="F", type=DatasourceType.S3_CLOUDFRONT, base_url=zarr_server)
        s.add(ds)
        await s.commit()
        datasource_id = ds.id
    app.state.db_engine = engine
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        res = await client.post(
            "/api/admin/datasets",
            json={
                "datasource_id": str(datasource_id),
                "name": "Nope",
                "slug": "nope",
                "path": "does_not_exist.zarr",
                "is_public": True,
            },
            headers=AUTH_HEADER,
        )
    assert res.status_code == 201
    async with AsyncSession(engine) as s:
        stores = (await s.exec(select(DatasetStore))).all()
    assert len(stores) == 1
    assert stores[0].is_active
    assert stores[0].datasource_id == datasource_id
    assert stores[0].path == "does_not_exist.zarr"


def _harvested(n_obs: int) -> dict:
    return dict(
        n_obs=n_obs, n_vars=5, zarr_version=3, obsm_keys=["X_umap"],
        obs_columns=["cell_type"], var_columns=[], layers=[],
        fetched_at=utcnow(), status="ok",
    )


async def test_metadata_follows_active_store():
    app = create_app(Settings(database_url="sqlite+aiosqlite://", admin_api_key=API_KEY))
    engine = create_engine("sqlite+aiosqlite://")
    async with engine.begin() as conn:
        await conn.run_sync(SQLModel.metadata.create_all)
    async with AsyncSession(engine, expire_on_commit=False) as s:
        ds = Datasource(name="CDN", type=DatasourceType.S3_CLOUDFRONT, base_url="https://x.test")
        collection = Collection(name="Study", slug="study")
        s.add_all([ds, collection])
        await s.flush()
        dataset = await make_dataset(
            s, datasource=ds, slug="atlas", collection_id=collection.id, is_public=True,
            metadata=_harvested(10),
        )
        b = await add_store(s, dataset, datasource_id=ds.id, path="b.zarr")
        s.add(DatasetStoreMetadata(store_id=b.id, **_harvested(20)))
        await activate_store(s, dataset, b)
        await s.commit()
    app.state.db_engine = engine

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        one = await client.get("/api/datasets/atlas")
        listing = await client.get("/api/datasets")
        admin = await client.get("/api/admin/datasets", headers=AUTH_HEADER)
        detail = await client.get("/api/collections/study")
    assert one.json()["metadata"]["n_obs"] == 20
    assert [d["metadata"]["n_obs"] for d in listing.json()["datasets"]] == [20]
    assert [d["metadata"]["n_obs"] for d in admin.json()["datasets"]] == [20]
    assert [d["metadata"]["n_obs"] for d in detail.json()["datasets"]] == [20]


async def test_readers_ignore_dataset_location_mirror():
    from unittest.mock import AsyncMock, MagicMock, patch

    from cell_explorer_agent import FakeLLMClient

    from cell_explorer_api.services.chat_session import make_chat_agent

    app = create_app(Settings(database_url="sqlite+aiosqlite://", admin_api_key=API_KEY))
    engine = create_engine("sqlite+aiosqlite://")
    async with engine.begin() as conn:
        await conn.run_sync(SQLModel.metadata.create_all)
    async with AsyncSession(engine, expire_on_commit=False) as s:
        real = Datasource(name="Real", type=DatasourceType.S3_CLOUDFRONT, base_url="https://real.test")
        other = Datasource(name="Other", type=DatasourceType.S3_CLOUDFRONT, base_url="https://other.test")
        s.add_all([real, other])
        await s.flush()
        dataset = await make_dataset(
            s, datasource=real, slug="atlas", path="real.zarr", is_public=True, chat_enabled=True
        )
        # Corrupt the mirror: nothing may read it.
        dataset.path = "WRONG.zarr"
        dataset.datasource_id = other.id
        s.add(dataset)
        await s.commit()
        real_id = str(real.id)
    app.state.db_engine = engine

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        one = await client.get("/api/datasets/atlas")
        access = await client.post("/api/datasets/atlas/access")
        admin = await client.get("/api/admin/datasets", headers=AUTH_HEADER)
    assert one.json()["url"] == "https://real.test/real.zarr"
    assert access.json()["url"] == "https://real.test/real.zarr"
    row = admin.json()["datasets"][0]
    assert (row["path"], row["datasource_id"]) == ("real.zarr", real_id)

    class _User:
        roles: list[str] = []

    anndata = MagicMock(n_obs=1, n_vars=1, obsm_keys=[], obs_columns=[])
    async with AsyncSession(engine, expire_on_commit=False) as s:
        with patch("cell_explorer_api.services.chat_session.ZarrStore") as zs, \
             patch("cell_explorer_api.services.chat_session.AnnDataStore") as ads, \
             patch("cell_explorer_api.services.chat_session.StrataStore") as ss:
            zs.open = AsyncMock(return_value=MagicMock())
            ads.open = AsyncMock(return_value=anndata)
            ss.open = AsyncMock(return_value=MagicMock())
            await make_chat_agent(
                user=_User(), dataset_slug="atlas", db=s, settings=MagicMock(),
                llm=FakeLLMClient(scripts=[]),
            )
    assert zs.open.call_args.args[0] == "https://real.test/real.zarr"


async def test_add_store_copies_the_live_links_and_view(session):
    from cell_explorer_api.db.models import DatasetFieldBinding, Field

    session.add(Field(key="cell_type", label="Cell type", kind="schema", canonical="cell_type", suggested=[]))
    await session.flush()
    view = {"gene": "CD3E"}
    base = await _dataset(session)
    dataset = await make_dataset(
        session, datasource=await session.get(Datasource, base.datasource_id),
        slug=f"c-{uuid.uuid4().hex[:6]}", bindings={"cell_type": ("ct", None)}, default_view=view,
    )
    live = await get_active_store(session, dataset.id)
    new = await add_store(session, dataset, datasource_id=dataset.datasource_id, path="a.zarr")
    assert new.default_view == view
    rows = (await session.exec(
        select(DatasetFieldBinding).where(DatasetFieldBinding.store_id == new.id))).all()
    assert [(r.field_key, r.source_column, r.constant) for r in rows] == [("cell_type", "ct", None)]
    rows[0].source_column = "other"
    await session.flush()
    live_rows = (await session.exec(
        select(DatasetFieldBinding).where(DatasetFieldBinding.store_id == live.id))).all()
    assert [r.source_column for r in live_rows] == ["ct"]


async def test_add_store_numbers_versions(session):
    dataset = await _dataset(session)
    live = await get_active_store(session, dataset.id)
    b = await add_store(session, dataset, datasource_id=dataset.datasource_id, path="a.zarr")
    c = await add_store(session, dataset, datasource_id=dataset.datasource_id, path="b.zarr")
    assert (live.version, b.version, c.version) == (1, 2, 3)
    await session.rollback()


async def test_version_not_reused_after_delete(session):
    dataset = await _dataset(session)
    await add_store(session, dataset, datasource_id=dataset.datasource_id, path="a.zarr")
    newest = await add_store(session, dataset, datasource_id=dataset.datasource_id, path="b.zarr")
    assert newest.version == 3
    await session.delete(newest)
    await session.flush()
    again = await add_store(session, dataset, datasource_id=dataset.datasource_id, path="c.zarr")
    assert again.version == 4
    await session.rollback()


async def test_activate_sets_last_live_at(session):
    dataset = await _dataset(session)
    v1 = await get_active_store(session, dataset.id)
    first = v1.last_live_at
    assert first is not None
    v2 = await add_store(session, dataset, datasource_id=dataset.datasource_id, path="a.zarr")
    assert v2.last_live_at is None
    await asyncio.sleep(0.01)
    await activate_store(session, dataset, v2)
    assert v2.last_live_at is not None
    await asyncio.sleep(0.01)
    await activate_store(session, dataset, v1)
    assert v1.last_live_at > first
    assert v2.last_live_at is not None and not v2.is_active
    await session.rollback()
