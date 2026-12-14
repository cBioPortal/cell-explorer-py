"""Admin endpoints for a dataset's stores: add, refresh, preflight, activate, delete."""

import uuid
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from cell_explorer_api.auth.admin import require_admin
from cell_explorer_api.db import get_db
from cell_explorer_api.db.models import (
    Dataset,
    DatasetStore,
    DatasetStoreMetadata,
    Datasource,
)
from cell_explorer_api.routes.admin import (
    DatasetAdminResponse,
    DatasetMetadataAdminResponse,
    _dataset_to_admin_response,
    _metadata_response,
)
from cell_explorer_api.services.dataset_stores import (
    StoreConflict,
    activate_store,
    add_store,
    get_active_store,
)
from cell_explorer_api.services.facets import FacetDefinition, load_filters
from cell_explorer_api.services.metadata_harvest import harvest_and_store
from cell_explorer_api.services.store_checks import (
    default_view_warnings,
    explorable_problems,
    load_gene_names,
    not_explorable,
    store_change_warnings,
)

router = APIRouter(
    prefix="/admin/datasets/{slug}/stores",
    tags=["admin"],
    dependencies=[Depends(require_admin)],
)


class StoreCreate(BaseModel):
    datasource_id: uuid.UUID
    path: str
    label: str | None = None


class StoreResponse(BaseModel):
    id: str
    datasource_id: str
    path: str
    label: str | None
    is_active: bool
    created_at: datetime
    metadata: DatasetMetadataAdminResponse | None
    explorable_problems: list[str]


class StoreListResponse(BaseModel):
    stores: list[StoreResponse]


class PreflightResponse(BaseModel):
    explorable_problems: list[str]
    warnings: list[str]


async def _dataset_or_404(db: AsyncSession, slug: str) -> Dataset:
    dataset = (await db.exec(select(Dataset).where(Dataset.slug == slug))).first()
    if dataset is None:
        raise HTTPException(status_code=404, detail="Dataset not found")
    return dataset


async def _store_or_404(db: AsyncSession, dataset: Dataset, store_id: uuid.UUID) -> DatasetStore:
    store = (
        await db.exec(
            select(DatasetStore).where(
                DatasetStore.id == store_id, DatasetStore.dataset_id == dataset.id
            )
        )
    ).first()
    if store is None:
        raise HTTPException(status_code=404, detail="Store not found")
    return store


async def _datasource(db: AsyncSession, store: DatasetStore) -> Datasource:
    return (await db.exec(select(Datasource).where(Datasource.id == store.datasource_id))).one()


async def _metadata(db: AsyncSession, store_id: uuid.UUID) -> DatasetStoreMetadata | None:
    return (
        await db.exec(
            select(DatasetStoreMetadata).where(DatasetStoreMetadata.store_id == store_id)
        )
    ).first()


def _store_response(
    store: DatasetStore,
    dataset: Dataset,
    metadata: DatasetStoreMetadata | None,
    definitions: list[FacetDefinition],
) -> StoreResponse:
    return StoreResponse(
        id=str(store.id),
        datasource_id=str(store.datasource_id),
        path=store.path,
        label=store.label,
        is_active=store.is_active,
        created_at=store.created_at,
        metadata=_metadata_response(metadata, dataset, definitions),
        explorable_problems=explorable_problems(metadata),
    )


@router.get("")
async def list_stores(slug: str, db: AsyncSession = Depends(get_db)) -> StoreListResponse:
    dataset = await _dataset_or_404(db, slug)
    stores = (
        await db.exec(
            select(DatasetStore)
            .where(DatasetStore.dataset_id == dataset.id)
            .order_by(DatasetStore.is_active.desc(), DatasetStore.created_at.desc())
        )
    ).all()
    definitions = list(await load_filters(db, enabled_only=True))
    return StoreListResponse(
        stores=[
            _store_response(s, dataset, await _metadata(db, s.id), definitions) for s in stores
        ]
    )


@router.post("", status_code=201)
async def create_store(
    slug: str, payload: StoreCreate, db: AsyncSession = Depends(get_db)
) -> StoreResponse:
    dataset = await _dataset_or_404(db, slug)
    datasource = (
        await db.exec(select(Datasource).where(Datasource.id == payload.datasource_id))
    ).first()
    if datasource is None:
        raise HTTPException(status_code=422, detail="Datasource not found")
    try:
        store = await add_store(
            db, dataset, datasource_id=datasource.id, path=payload.path, label=payload.label
        )
    except StoreConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    # Commit before the network harvest so SQLite's write lock is not held
    # across it. The store stays registered, inactive, if the harvest fails.
    await db.commit()
    for row in (dataset, datasource, store):
        await db.refresh(row)
    metadata = await harvest_and_store(db, dataset, store, datasource)
    await db.commit()
    await db.refresh(dataset)
    await db.refresh(store)
    await db.refresh(metadata)
    definitions = list(await load_filters(db, enabled_only=True))
    return _store_response(store, dataset, metadata, definitions)


@router.post("/{store_id}/refresh")
async def refresh_store(
    slug: str, store_id: uuid.UUID, db: AsyncSession = Depends(get_db)
) -> StoreResponse:
    dataset = await _dataset_or_404(db, slug)
    store = await _store_or_404(db, dataset, store_id)
    metadata = await harvest_and_store(db, dataset, store, await _datasource(db, store))
    await db.commit()
    await db.refresh(dataset)
    await db.refresh(store)
    await db.refresh(metadata)
    definitions = list(await load_filters(db, enabled_only=True))
    return _store_response(store, dataset, metadata, definitions)


@router.get("/{store_id}/preflight")
async def preflight_store(
    slug: str, store_id: uuid.UUID, db: AsyncSession = Depends(get_db)
) -> PreflightResponse:
    dataset = await _dataset_or_404(db, slug)
    store = await _store_or_404(db, dataset, store_id)
    metadata = await _metadata(db, store.id)
    gene_names = None
    if (dataset.default_view or {}).get("gene"):
        gene_names = await load_gene_names(dataset, store, await _datasource(db, store))
    active = await get_active_store(db, dataset.id)
    definitions = await load_filters(db, enabled_only=True)
    change = store_change_warnings(
        await _metadata(db, active.id), metadata, dataset.facet_columns, definitions
    )
    return PreflightResponse(
        explorable_problems=explorable_problems(metadata),
        warnings=default_view_warnings(dataset.default_view, metadata, gene_names) + change,
    )


@router.post("/{store_id}/activate")
async def activate(
    slug: str, store_id: uuid.UUID, db: AsyncSession = Depends(get_db)
) -> DatasetAdminResponse:
    dataset = await _dataset_or_404(db, slug)
    store = await _store_or_404(db, dataset, store_id)
    metadata = await _metadata(db, store.id)
    if not store.is_active:
        problems = explorable_problems(metadata)
        if problems:
            raise not_explorable(problems)
        try:
            await activate_store(db, dataset, store)
            await db.commit()
        except IntegrityError:
            # Postgres: a concurrent switch to another store took the
            # one-active index first.
            await db.rollback()
            raise HTTPException(status_code=409, detail="another activation is in progress")
        await db.refresh(dataset)
        await db.refresh(store)
        if metadata is not None:
            await db.refresh(metadata)
    definitions = await load_filters(db, enabled_only=True)
    return _dataset_to_admin_response(dataset, store, metadata, definitions)


@router.delete("/{store_id}", status_code=204)
async def delete_store(
    slug: str, store_id: uuid.UUID, db: AsyncSession = Depends(get_db)
) -> Response:
    dataset = await _dataset_or_404(db, slug)
    store = await _store_or_404(db, dataset, store_id)
    if store.is_active:
        raise HTTPException(status_code=409, detail="Cannot delete the active store")
    metadata = await _metadata(db, store.id)
    if metadata is not None:
        await db.delete(metadata)
        await db.flush()
    await db.delete(store)
    await db.commit()
    return Response(status_code=204)
