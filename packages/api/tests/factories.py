"""Test data builders shared across the suite."""

from cell_explorer_api.db.models import Dataset, DatasetStore, DatasetStoreMetadata, Datasource


async def make_dataset(
    session,
    *,
    datasource: Datasource,
    slug: str,
    path: str | None = None,
    metadata: dict | None = None,
    **fields,
) -> Dataset:
    """A dataset with its active store and, if `metadata` is given, that store's metadata row.

    `path` defaults to "<slug>.zarr" and `name` to the slug. Flushed, not committed.
    """
    path = path if path is not None else f"{slug}.zarr"
    fields.setdefault("name", slug)
    dataset = Dataset(datasource_id=datasource.id, slug=slug, path=path, **fields)
    session.add(dataset)
    await session.flush()
    store = DatasetStore(
        dataset_id=dataset.id, datasource_id=datasource.id, path=path, is_active=True
    )
    session.add(store)
    await session.flush()
    if metadata is not None:
        session.add(DatasetStoreMetadata(store_id=store.id, **metadata))
        await session.flush()
    return dataset
