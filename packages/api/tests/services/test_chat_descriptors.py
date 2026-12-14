"""Chat reads the store's effective descriptors: gene column and value type."""

from contextlib import contextmanager
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import pytest_asyncio
from cell_explorer_agent import FakeLLMClient
from cell_explorer_agent.prompt.system import build_system_prompt
from sqlalchemy.ext.asyncio import create_async_engine
from sqlmodel import SQLModel, select
from sqlmodel.ext.asyncio.session import AsyncSession

from cell_explorer_api.db.models import (
    DatasetStore,
    DatasetStoreMetadata,
    Datasource,
    DatasourceType,
)
from cell_explorer_api.services import chat_session
from cell_explorer_api.services.chat_session import make_chat_agent
from factories import make_dataset

DETECTED = {
    "x_value_type": "raw_counts",
    "gene_symbol_column": "feature_name",
    "gene_id_type": "ensembl",
    "gene_reference": "unknown",
}


class _User:
    roles: list[str] = []


@pytest_asyncio.fixture()
async def session():
    chat_session._dataset_ctx_cache.clear()
    engine = create_async_engine("sqlite+aiosqlite://")
    async with engine.begin() as conn:
        await conn.run_sync(SQLModel.metadata.create_all)
    async with AsyncSession(engine, expire_on_commit=False) as s:
        ds = Datasource(name="d", type=DatasourceType.S3_CLOUDFRONT, base_url="https://cdn.example.com")
        s.add(ds)
        await s.flush()
        await make_dataset(
            s, datasource=ds, slug="pub", is_public=True, chat_enabled=True,
            metadata=dict(
                n_obs=10, n_vars=5, zarr_version=3, obsm_keys=[], obs_columns=[],
                var_columns=["feature_name", "gene_symbols"], layers=[], x_dtype="float32",
                x_encoding="array", fetched_at=datetime.now(timezone.utc).replace(tzinfo=None),
                status="ok", obs_facets={}, descriptors=DETECTED,
            ),
        )
        await s.commit()
        yield s
    chat_session._dataset_ctx_cache.clear()


@contextmanager
def _patched_zarr():
    anndata = MagicMock(n_obs=10, n_vars=20, obsm_keys=[], obs_columns=[])
    with patch.object(chat_session, "ZarrStore") as zs, \
         patch.object(chat_session, "AnnDataStore") as ads, \
         patch.object(chat_session, "StrataStore") as ss, \
         patch.object(chat_session, "AnnDataZarrAccess", wraps=chat_session.AnnDataZarrAccess) as adapter_cls:
        zs.open = AsyncMock(return_value=MagicMock())
        ads.open = AsyncMock(return_value=anndata)
        ss.open = AsyncMock(return_value=MagicMock())
        yield adapter_cls


async def _agent(session):
    return await make_chat_agent(
        user=_User(), dataset_slug="pub", db=session, settings=MagicMock(),
        llm=FakeLLMClient(scripts=[]),
    )


async def _store(session) -> DatasetStore:
    return (await session.exec(select(DatasetStore))).one()


@pytest.mark.asyncio
async def test_adapter_uses_detected_column_and_context_has_value_type(session):
    with _patched_zarr() as adapter_cls:
        agent = await _agent(session)
    assert adapter_cls.call_args.kwargs["gene_symbol_column"] == "feature_name"
    assert agent.dataset_ctx.x_value_type == "raw_counts"


@pytest.mark.asyncio
async def test_override_beats_detected(session):
    store = await _store(session)
    store.descriptor_overrides = {"gene_symbol_column": "gene_symbols", "x_value_type": "log_normalized"}
    session.add(store)
    await session.commit()
    with _patched_zarr() as adapter_cls:
        agent = await _agent(session)
    assert adapter_cls.call_args.kwargs["gene_symbol_column"] == "gene_symbols"
    assert agent.dataset_ctx.x_value_type == "log_normalized"
    assert "Expression values: log_normalized" in build_system_prompt(agent.dataset_ctx)


@pytest.mark.asyncio
async def test_never_harvested_store_uses_var_index_and_unknown(session):
    store = await _store(session)
    meta = await session.get(DatasetStoreMetadata, store.id)
    await session.delete(meta)
    await session.commit()
    with _patched_zarr() as adapter_cls:
        agent = await _agent(session)
    assert adapter_cls.call_args.kwargs["gene_symbol_column"] is None
    assert agent.dataset_ctx.x_value_type == "unknown"
    assert "Expression values" not in build_system_prompt(agent.dataset_ctx)


@pytest.mark.asyncio
async def test_override_change_reaches_the_next_chat(session):
    with _patched_zarr():
        first = await _agent(session)
    assert first.dataset_ctx.x_value_type == "raw_counts"

    store = await _store(session)
    store.descriptor_overrides = {"x_value_type": "scaled"}
    session.add(store)
    await session.commit()
    with _patched_zarr():
        second = await _agent(session)
    assert second.dataset_ctx.x_value_type == "scaled"


@pytest.mark.asyncio
async def test_refresh_change_without_updated_at_bump_reaches_the_next_chat(session):
    with _patched_zarr():
        first = await _agent(session)
    assert first.dataset_ctx.x_value_type == "raw_counts"

    store = await _store(session)
    meta = await session.get(DatasetStoreMetadata, store.id)
    meta.descriptors = {**DETECTED, "x_value_type": "log_normalized"}
    session.add(meta)
    await session.commit()  # a harvest does not touch dataset.updated_at
    with _patched_zarr():
        second = await _agent(session)
    assert second.dataset_ctx.x_value_type == "log_normalized"
