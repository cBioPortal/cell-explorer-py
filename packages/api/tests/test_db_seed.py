"""`make db-seed` gives a fresh dev database the default filters."""

import pytest
from sqlalchemy.ext.asyncio import create_async_engine
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from cell_explorer_api.db.models import Filter
from cell_explorer_api.db.seed import seed


@pytest.mark.asyncio
async def test_seed_inserts_default_filters_once(tmp_path):
    url = f"sqlite+aiosqlite:///{tmp_path / 'seed.db'}"
    await seed(url)
    engine = create_async_engine(url)
    async with AsyncSession(engine) as session:
        rows = (await session.exec(select(Filter).order_by(Filter.order))).all()
    await engine.dispose()
    assert [r.key for r in rows] == ["tissue", "cell_type", "disease", "assay"]
    assert rows[0].suggested == ["organ", "tissue_site"]
