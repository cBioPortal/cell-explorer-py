"""`make db-seed` gives a fresh dev database the default filters."""

import pytest
from sqlalchemy.ext.asyncio import create_async_engine
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from cell_explorer_api.db.models import Field, Filter
from cell_explorer_api.db.seed import seed


@pytest.mark.asyncio
async def test_seed_inserts_default_filters_once(tmp_path):
    url = f"sqlite+aiosqlite:///{tmp_path / 'seed.db'}"
    await seed(url)
    engine = create_async_engine(url)
    async with AsyncSession(engine) as session:
        rows = (await session.exec(select(Filter).order_by(Filter.order))).all()
        fields = {f.key: f for f in (await session.exec(select(Field))).all()}
    await engine.dispose()
    assert [r.key for r in rows] == ["tissue", "cell_type", "disease", "assay"]
    assert fields["tissue"].suggested == ["organ", "tissue_site"]
    assert len(fields) == 11


@pytest.mark.asyncio
async def test_seed_gives_each_dataset_one_active_store(tmp_path):
    from cell_explorer_api.db.models import Dataset, DatasetStore

    url = f"sqlite+aiosqlite:///{tmp_path / 'seed.db'}"
    await seed(url)
    engine = create_async_engine(url)
    async with AsyncSession(engine) as session:
        datasets = (await session.exec(select(Dataset))).all()
        stores = (await session.exec(select(DatasetStore))).all()
    await engine.dispose()
    assert datasets
    for dataset in datasets:
        mine = [s for s in stores if s.dataset_id == dataset.id]
        assert len(mine) == 1 and mine[0].is_active
        assert (mine[0].datasource_id, mine[0].path) == (dataset.datasource_id, dataset.path)
