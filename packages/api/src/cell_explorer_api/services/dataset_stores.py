"""Stores of a dataset: converted copies, exactly one of which is active."""

import uuid

from fastapi import HTTPException
from sqlalchemy import and_, update
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from cell_explorer_api.db.models import (
    Dataset,
    DatasetFieldBinding,
    DatasetStore,
    Datasource,
    utcnow,
)

# Join condition from a dataset to its active store. Metadata readers go
# `.join(DatasetStore, ACTIVE_STORE_JOIN).outerjoin(DatasetStoreMetadata, ...)`.
ACTIVE_STORE_JOIN = and_(
    DatasetStore.dataset_id == Dataset.id,
    DatasetStore.is_active == True,  # noqa: E712 — SQL expression, not a Python test
)


def store_url(datasource: Datasource, store: DatasetStore) -> str:
    """The store's URL as clients see it."""
    return f"{datasource.base_url}/{store.path}"


def store_fetch_url(datasource: Datasource, store: DatasetStore) -> str:
    """The store's URL for server-side fetches (internal host when configured)."""
    return f"{datasource.fetch_base_url}/{store.path}"


class StoreConflict(Exception):
    """The dataset already has a store at this datasource and path."""


async def add_store(
    db: AsyncSession,
    dataset: Dataset,
    *,
    datasource_id: uuid.UUID,
    path: str,
    label: str | None = None,
    copy_from: DatasetStore | None = None,
) -> DatasetStore:
    """Add an inactive store, numbered with the dataset's next version, that starts
    as a copy of `copy_from`'s field bindings and default view (default: the
    dataset's active store, if any). Flushed, not committed."""
    existing = (
        await db.exec(
            select(DatasetStore).where(
                DatasetStore.dataset_id == dataset.id,
                DatasetStore.datasource_id == datasource_id,
                DatasetStore.path == path,
            )
        )
    ).first()
    if existing is not None:
        raise StoreConflict(f"Dataset already has a store at {path}")
    if copy_from is None:
        copy_from = (
            await db.exec(
                select(DatasetStore).where(
                    DatasetStore.dataset_id == dataset.id, DatasetStore.is_active.is_(True)
                )
            )
        ).first()
    # One statement takes the next number, so two stores added at once differ.
    version = (
        await db.exec(
            update(Dataset)
            .where(Dataset.id == dataset.id)
            .values(last_store_version=Dataset.last_store_version + 1)
            .returning(Dataset.last_store_version)
        )
    ).scalar_one()
    store = DatasetStore(
        dataset_id=dataset.id, datasource_id=datasource_id, path=path, label=label, version=version,
        default_view=dict(copy_from.default_view) if copy_from and copy_from.default_view else None,
    )
    db.add(store)
    await db.flush()
    if copy_from is not None:
        rows = await db.exec(
            select(DatasetFieldBinding).where(DatasetFieldBinding.store_id == copy_from.id)
        )
        for b in rows:
            db.add(DatasetFieldBinding(
                store_id=store.id, field_key=b.field_key,
                source_column=b.source_column, constant=b.constant, id_column=b.id_column,
            ))
        await db.flush()
    return store


async def get_active_store(db: AsyncSession, dataset_id: uuid.UUID) -> DatasetStore:
    return (
        await db.exec(
            select(DatasetStore).where(
                DatasetStore.dataset_id == dataset_id, DatasetStore.is_active.is_(True)
            )
        )
    ).one()


async def store_of(
    db: AsyncSession, dataset: Dataset, store_id: uuid.UUID | None
) -> DatasetStore:
    """The dataset's store `store_id`, or its active store when None.

    A store id that is not one of this dataset's stores is a 404.
    """
    if store_id is None:
        return await get_active_store(db, dataset.id)
    store = await db.get(DatasetStore, store_id)
    if store is None or store.dataset_id != dataset.id:
        raise HTTPException(status_code=404, detail="Store not found")
    return store


async def activate_store(db: AsyncSession, dataset: Dataset, store: DatasetStore) -> None:
    """Make `store` the active one and mirror it onto the dataset. Not committed."""
    if store.is_active:
        return
    current = (
        await db.exec(
            select(DatasetStore).where(
                DatasetStore.dataset_id == dataset.id, DatasetStore.is_active.is_(True)
            )
        )
    ).first()
    if current is not None:
        current.is_active = False
        db.add(current)
        # The partial unique index rejects two active rows, so the old one must
        # be written before the new one.
        await db.flush()
    store.is_active = True
    store.last_live_at = utcnow()
    db.add(store)
    dataset.datasource_id = store.datasource_id
    dataset.path = store.path
    dataset.updated_at = utcnow()
    db.add(dataset)
    await db.flush()
