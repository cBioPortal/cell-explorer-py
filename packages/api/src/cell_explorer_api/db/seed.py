"""Seed the database with sample datasources and datasets for development."""

import asyncio
import importlib.util
from pathlib import Path

from sqlalchemy.ext.asyncio import create_async_engine
from sqlmodel import SQLModel, select
from sqlmodel.ext.asyncio.session import AsyncSession

from cell_explorer_api.config import Settings
from cell_explorer_api.db.models import Dataset, Datasource, DatasourceType, Field, Filter
from cell_explorer_api.services.dataset_stores import activate_store, add_store


def _load_migration(name: str):
    path = next((Path(__file__).parents[3] / "alembic/versions").glob(f"{name}_*.py"))
    spec = importlib.util.spec_from_file_location(f"migration_{name}", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def add_default_filters(session: AsyncSession) -> None:
    """Add the schema fields and the four default filters, as the migrations seed them.

    The caller commits.
    """
    suggested = {key: names for key, _, _, _, names in _load_migration("e3a9c7f1b2d4").SEED_FILTERS}
    fields = (*_load_migration("b8e2f4a6c1d3").SEED_FIELDS,
              *_load_migration("e5a1c3b7d9f2").NEW_FIELDS)
    for key, label, canonical in fields:
        session.add(Field(key=key, label=label, kind="schema", canonical=canonical,
                          suggested=suggested.get(key, [])))
    for key, _, order, _, _ in _load_migration("e3a9c7f1b2d4").SEED_FILTERS:
        session.add(Filter(key=key, order=order))


async def seed(database_url: str) -> None:
    """Create tables and insert sample data."""
    engine = create_async_engine(database_url)

    async with engine.begin() as conn:
        await conn.run_sync(SQLModel.metadata.create_all)

    async with AsyncSession(engine) as session:
        # create_all skips the migration, so add the default filters here.
        if (await session.exec(select(Filter))).first() is None:
            add_default_filters(session)

        # Public datasource — dev server serving zarr stores without auth
        public_dev = Datasource(
            name="Local Dev Server",
            type=DatasourceType.S3_CLOUDFRONT,
            base_url="https://localhost:3005",
        )

        # Private datasource — zarr-auth-proxy requiring JWT bearer tokens
        zarr_proxy = Datasource(
            name="Zarr Auth Proxy",
            type=DatasourceType.HTTP_TOKEN,
            base_url="http://localhost:8002",
            credential_ref="LOCAL",
        )

        session.add(public_dev)
        session.add(zarr_proxy)
        await session.flush()

        datasets = [
            Dataset(
                datasource_id=public_dev.id,
                name="PBMC 3K (Public)",
                slug="pbmc3k-public",
                path="pbmc3k.zarr",
                description="Public PBMC 3K single-cell dataset",
                is_public=True,
                chat_enabled=True,
            ),
            Dataset(
                datasource_id=zarr_proxy.id,
                name="PBMC 3K (Private)",
                slug="pbmc3k-private",
                path="pbmc3k.zarr",
                description="Private PBMC 3K behind zarr-auth-proxy",
                is_public=False,
                required_roles=["test-role"],
                chat_enabled=True,
            ),
        ]
        for ds in datasets:
            session.add(ds)
        await session.flush()
        for ds in datasets:
            store = await add_store(session, ds, datasource_id=ds.datasource_id, path=ds.path)
            await activate_store(session, ds, store)

        await session.commit()

    await engine.dispose()
    print(f"Seeded {len(datasets)} datasets across 2 datasources.")


def main():
    settings = Settings()
    asyncio.run(seed(settings.effective_database_url))


if __name__ == "__main__":
    main()
