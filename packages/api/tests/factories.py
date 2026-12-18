"""Test data builders shared across the suite."""

from collections.abc import Iterator, Mapping
from contextlib import contextmanager

from sqlalchemy import event

from cell_explorer_api.db.models import (
    Dataset,
    DatasetFieldBinding,
    DatasetStore,
    DatasetStoreMetadata,
    Datasource,
    ReferenceRelease,
    utcnow,
)
from cell_explorer_api.reference.releases import REFERENCES


async def make_dataset(
    session,
    *,
    datasource: Datasource,
    slug: str,
    path: str | None = None,
    metadata: dict | None = None,
    bindings: Mapping[str, tuple[str | None, str | None]] | None = None,
    default_view: dict | None = None,
    **fields,
) -> Dataset:
    """A dataset with its active store and, if `metadata` is given, that store's metadata row.

    `bindings` maps field key -> (source_column, constant): one binding row each
    ((None, None) = none) on the active store, which also gets `default_view`.
    The fields must exist. `path` defaults to
    "<slug>.zarr" and `name` to the slug. Flushed, not committed.
    """
    path = path if path is not None else f"{slug}.zarr"
    fields.setdefault("name", slug)
    dataset = Dataset(
        datasource_id=datasource.id, slug=slug, path=path, last_store_version=1, **fields
    )
    session.add(dataset)
    await session.flush()
    store = DatasetStore(
        dataset_id=dataset.id, datasource_id=datasource.id, path=path, version=1, is_active=True,
        last_live_at=utcnow(), default_view=default_view,
    )
    session.add(store)
    await session.flush()
    if metadata is not None:
        session.add(DatasetStoreMetadata(store_id=store.id, **metadata))
        await session.flush()
    for key, (column, constant) in (bindings or {}).items():
        session.add(DatasetFieldBinding(
            store_id=store.id, field_key=key, source_column=column, constant=constant,
        ))
    if bindings:
        await session.flush()
    return dataset


async def seed_reference_releases(session) -> None:
    """One active release per vendored reference file, as the migration seeds them."""
    for ref in REFERENCES:
        session.add(ReferenceRelease(
            kind=ref.kind, name=ref.name, organism=ref.organism, version=ref.version, active=True,
        ))
    await session.flush()


@contextmanager
def count_queries(engine) -> Iterator[dict[str, int]]:
    """Count the statements `engine` sends while the block runs: `counter["n"]`."""
    counter = {"n": 0}

    def _count(*_):
        counter["n"] += 1

    event.listen(engine.sync_engine, "before_cursor_execute", _count)
    try:
        yield counter
    finally:
        event.remove(engine.sync_engine, "before_cursor_execute", _count)
