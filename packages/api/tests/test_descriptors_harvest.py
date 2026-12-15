"""Descriptors are detected at harvest and stored with the other value columns."""

import pytest
import pytest_asyncio
from sqlmodel import SQLModel
from sqlmodel.ext.asyncio.session import AsyncSession

from log_events import log_events
from cell_explorer_api.db import create_engine
from cell_explorer_api.db.models import Datasource, DatasourceType
from cell_explorer_api.services import descriptors
from cell_explorer_api.services.dataset_stores import get_active_store
from cell_explorer_api.services.metadata_harvest import harvest_and_store
from factories import make_dataset

pytestmark = pytest.mark.asyncio(loop_scope="session")

COUNTS_DESCRIPTORS = {
    "x_value_type": "raw_counts",
    "gene_symbol_column": "feature_name",
    "gene_id_type": "ensembl",
    "gene_reference": "cellxgene:5.2.0",
    "ensembl_resolved_share": {"share": 0.4, "organism": "human", "release": "GENCODE v44"},
}


@pytest_asyncio.fixture(loop_scope="session")
async def session_and_parts(zarr_server):
    engine = create_engine("sqlite+aiosqlite://")
    async with engine.begin() as conn:
        await conn.run_sync(SQLModel.metadata.create_all)
    async with AsyncSession(engine, expire_on_commit=False) as session:
        ds = Datasource(name="Fixture", type=DatasourceType.S3_CLOUDFRONT, base_url=zarr_server)
        session.add(ds)
        await session.flush()
        dataset = await make_dataset(
            session, datasource=ds, slug="counts", path="counts_v3.zarr", is_public=True
        )
        store = await get_active_store(session, dataset.id)
        yield session, dataset, store, ds
    await engine.dispose()


async def test_harvest_records_descriptors(session_and_parts):
    session, dataset, store, ds = session_and_parts
    row = await harvest_and_store(session, dataset, store, ds)
    assert row.status == "ok"
    assert row.descriptors == COUNTS_DESCRIPTORS


async def test_failed_harvest_keeps_previous_descriptors(session_and_parts):
    session, dataset, store, ds = session_and_parts
    await harvest_and_store(session, dataset, store, ds)
    store.path = "does_not_exist.zarr"
    row = await harvest_and_store(session, dataset, store, ds)
    assert row.status == "error"
    assert row.descriptors == COUNTS_DESCRIPTORS


async def test_descriptor_failure_log_carries_dataset(session_and_parts, monkeypatch, caplog):
    session, dataset, store, ds = session_and_parts

    async def boom(*_a, **_k):
        raise OSError("chunk unreadable")

    monkeypatch.setattr(descriptors, "_sample_x", boom)
    row = await harvest_and_store(session, dataset, store, ds)
    assert row.status == "ok"
    assert row.descriptors["x_value_type"] == "unknown"
    (event,) = [e for e in log_events(caplog) if e["event"] == "harvest.descriptor_failed"]
    assert event["ds"] == "counts"
    assert event["descriptor"] == "x_value_type"
