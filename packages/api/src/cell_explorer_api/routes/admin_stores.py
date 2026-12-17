"""Admin endpoints for a dataset's stores: add, refresh, set the default view, preflight,
activate, delete."""

import uuid
from datetime import datetime
from collections.abc import Mapping
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel
from sqlalchemy import delete
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from cell_explorer_api.auth.admin import require_admin
from cell_explorer_api.db import get_db
from cell_explorer_api.db.models import (
    Dataset,
    DatasetFieldBinding,
    DatasetStore,
    DatasetStoreMetadata,
    Datasource,
    utcnow,
)
from cell_explorer_api.routes.admin import (
    DatasetAdminResponse,
    DatasetMetadataAdminResponse,
    _dataset_to_admin_response,
    _metadata_response,
)
from cell_explorer_api.routes.admin_bindings import FieldBindingResponse, binding_response, obs_names
from cell_explorer_api.services.value_map.view import ConstantKey, constant_keys, load_constant_terms
from cell_explorer_api.services.dataset_stores import (
    StoreConflict,
    activate_store,
    add_store,
    get_active_store,
    store_of,
)
from cell_explorer_api.services.default_view import DefaultViewError, validate_default_view
from cell_explorer_api.services.descriptors import (
    DESCRIPTOR_NAMES,
    Descriptors,
    effective_descriptors,
    validate_override,
)
from cell_explorer_api.services.fields import (
    Bindings,
    FieldDef,
    column_tags,
    load_bindings_for_stores,
    load_fields,
    load_id_columns_for_stores,
    load_store_bindings,
    load_store_id_columns,
    resolve_for_dataset,
)
from cell_explorer_api.services.metadata_harvest import harvest_and_store, suggest_on_activation
from cell_explorer_api.services.store_checks import (
    default_view_warnings,
    explorable_problems,
    load_gene_names,
    not_explorable,
    store_change_warnings,
)
from cell_explorer_api.services.value_map.view import build_value_map

router = APIRouter(
    prefix="/admin/datasets/{slug}/stores",
    tags=["admin"],
    dependencies=[Depends(require_admin)],
)


class StoreCreate(BaseModel):
    datasource_id: uuid.UUID
    path: str
    label: str | None = None
    copy_from: uuid.UUID | None = None


class StoreDescriptors(BaseModel):
    detected: Descriptors | None
    overrides: dict[str, Any]
    effective: Descriptors


class DescriptorValue(BaseModel):
    value: Any


class StoreUpdate(BaseModel):
    default_view: dict | None


class StoreResponse(BaseModel):
    id: str
    datasource_id: str
    path: str
    label: str | None
    version: int
    is_active: bool
    last_live_at: datetime | None  # None = never live
    created_at: datetime
    metadata: DatasetMetadataAdminResponse | None
    explorable_problems: list[str]
    descriptors: StoreDescriptors | None
    bindings: list[FieldBindingResponse]  # this store's links, against its own columns
    default_view: dict | None


class StoreListResponse(BaseModel):
    stores: list[StoreResponse]


class FieldDrift(BaseModel):
    """Value-map drift for one field; None counts = the candidate's values are not recorded."""

    field: str
    label: str
    unmapped: int | None
    orphaned: int | None


class PreflightResponse(BaseModel):
    explorable_problems: list[str]
    warnings: list[str]
    drift: list[FieldDrift] = []


async def _dataset_or_404(db: AsyncSession, slug: str) -> Dataset:
    dataset = (await db.exec(select(Dataset).where(Dataset.slug == slug))).first()
    if dataset is None:
        raise HTTPException(status_code=404, detail="Dataset not found")
    return dataset


async def _datasource(db: AsyncSession, store: DatasetStore) -> Datasource:
    return (await db.exec(select(Datasource).where(Datasource.id == store.datasource_id))).one()


async def _metadata(db: AsyncSession, store_id: uuid.UUID) -> DatasetStoreMetadata | None:
    return (
        await db.exec(
            select(DatasetStoreMetadata).where(DatasetStoreMetadata.store_id == store_id)
        )
    ).first()


def _store_descriptors(
    store: DatasetStore, metadata: DatasetStoreMetadata | None
) -> StoreDescriptors | None:
    if metadata is None:
        return None
    overrides = dict(store.descriptor_overrides or {})
    detected = metadata.descriptors
    return StoreDescriptors(
        detected=effective_descriptors(detected, {}) if detected is not None else None,
        overrides=overrides,
        effective=effective_descriptors(detected, overrides),
    )


def _store_response(
    store: DatasetStore,
    metadata: DatasetStoreMetadata | None,
    fields: tuple[FieldDef, ...],
    bindings: Bindings,
    id_columns: Mapping[str, str],
    constant_terms: Mapping[ConstantKey, str],
) -> StoreResponse:
    """`bindings` and `id_columns` are `store`'s own rows, resolved against its own columns."""
    resolved = resolve_for_dataset(metadata, bindings, fields)
    return StoreResponse(
        id=str(store.id),
        datasource_id=str(store.datasource_id),
        path=store.path,
        label=store.label,
        version=store.version,
        is_active=store.is_active,
        last_live_at=store.last_live_at,
        created_at=store.created_at,
        metadata=_metadata_response(metadata, column_tags(resolved, fields)),
        explorable_problems=explorable_problems(metadata),
        descriptors=_store_descriptors(store, metadata),
        bindings=[
            binding_response(r, id_columns.get(r.field), obs_names(metadata), constant_terms, store.dataset_id)
            for r in resolved.values()
        ],
        default_view=store.default_view,
    )


async def _load_store_response(
    db: AsyncSession, store: DatasetStore, metadata: DatasetStoreMetadata | None
) -> StoreResponse:
    bindings = await load_store_bindings(db, store.id)
    return _store_response(
        store, metadata, await load_fields(db), bindings, await load_store_id_columns(db, store.id),
        await load_constant_terms(db, constant_keys(store.dataset_id, bindings)),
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
    fields = await load_fields(db)
    bindings = await load_bindings_for_stores(db, [s.id for s in stores])
    id_columns = await load_id_columns_for_stores(db, [s.id for s in stores])
    terms = await load_constant_terms(
        db, set().union(*(constant_keys(dataset.id, bindings[s.id]) for s in stores)))
    return StoreListResponse(
        stores=[
            _store_response(s, await _metadata(db, s.id), fields, bindings[s.id], id_columns[s.id], terms)
            for s in stores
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
    source = None
    if payload.copy_from is not None:
        source = (
            await db.exec(
                select(DatasetStore).where(
                    DatasetStore.id == payload.copy_from, DatasetStore.dataset_id == dataset.id
                )
            )
        ).first()
        if source is None:
            raise HTTPException(status_code=422, detail="Store to copy from not found")
    try:
        store = await add_store(
            db, dataset, datasource_id=datasource.id, path=payload.path, label=payload.label,
            copy_from=source,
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
    return await _load_store_response(db, store, metadata)


@router.post("/{store_id}/refresh")
async def refresh_store(
    slug: str, store_id: uuid.UUID, db: AsyncSession = Depends(get_db)
) -> StoreResponse:
    dataset = await _dataset_or_404(db, slug)
    store = await store_of(db, dataset, store_id)
    metadata = await harvest_and_store(db, dataset, store, await _datasource(db, store))
    await db.commit()
    await db.refresh(dataset)
    await db.refresh(store)
    await db.refresh(metadata)
    return await _load_store_response(db, store, metadata)


@router.put("/{store_id}")
async def update_store(
    slug: str, store_id: uuid.UUID, payload: StoreUpdate, db: AsyncSession = Depends(get_db)
) -> StoreResponse:
    """Set this store's default view (None clears it)."""
    dataset = await _dataset_or_404(db, slug)
    store = await store_of(db, dataset, store_id)
    view = payload.default_view
    if view is not None:
        try:
            view = validate_default_view(view)
        except DefaultViewError as exc:
            raise HTTPException(status_code=422, detail=f"invalid default_view: {exc}")
    if view != store.default_view:
        store.default_view = view
        dataset.updated_at = utcnow()
        await db.commit()
        await db.refresh(store)
    return await _load_store_response(db, store, await _metadata(db, store.id))


async def _set_overrides(
    db: AsyncSession, dataset: Dataset, store: DatasetStore, overrides: dict
) -> StoreResponse:
    """Persist `overrides` (a new dict) and signal caches only when they changed."""
    if overrides != (store.descriptor_overrides or {}):
        store.descriptor_overrides = overrides
        dataset.updated_at = utcnow()
        await db.commit()
        await db.refresh(dataset)
        await db.refresh(store)
    return await _load_store_response(db, store, await _metadata(db, store.id))


def _known_descriptor(name: str) -> None:
    if name not in DESCRIPTOR_NAMES:
        raise HTTPException(status_code=404, detail="Unknown descriptor")


@router.put("/{store_id}/descriptors/{name}")
async def put_descriptor(
    slug: str,
    store_id: uuid.UUID,
    name: str,
    payload: DescriptorValue,
    db: AsyncSession = Depends(get_db),
) -> StoreResponse:
    _known_descriptor(name)
    dataset = await _dataset_or_404(db, slug)
    store = await store_of(db, dataset, store_id)
    metadata = await _metadata(db, store.id)
    try:
        value = validate_override(
            name, payload.value, metadata.var_columns if metadata is not None else None
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    return await _set_overrides(
        db, dataset, store, {**(store.descriptor_overrides or {}), name: value}
    )


@router.delete("/{store_id}/descriptors/{name}")
async def delete_descriptor(
    slug: str, store_id: uuid.UUID, name: str, db: AsyncSession = Depends(get_db)
) -> StoreResponse:
    _known_descriptor(name)
    dataset = await _dataset_or_404(db, slug)
    store = await store_of(db, dataset, store_id)
    overrides = {k: v for k, v in (store.descriptor_overrides or {}).items() if k != name}
    return await _set_overrides(db, dataset, store, overrides)


async def _value_map_drift(
    db: AsyncSession, dataset: Dataset, metadata: DatasetStoreMetadata | None,
    bindings: Bindings, fields: tuple[FieldDef, ...],
) -> list[FieldDrift]:
    """Fields whose map would have new values or orphaned entries on this store.

    `bindings` are the candidate store's own links.
    """
    resolved = resolve_for_dataset(metadata, bindings, fields)
    view = await build_value_map(db, dataset.id, metadata, resolved, fields)
    labels = {f.key: f.label for f in fields}
    facts = (metadata.value_facts if metadata is not None else None) or {}
    out = []
    for fm in view.fields:
        r = resolved[fm.field]
        if r.constant is None and r.column not in facts:
            out.append(FieldDrift(field=fm.field, label=labels[fm.field],
                                  unmapped=None, orphaned=None))
        elif fm.counts.unmapped or fm.orphaned:
            out.append(FieldDrift(field=fm.field, label=labels[fm.field],
                                  unmapped=fm.counts.unmapped, orphaned=len(fm.orphaned)))
    return out


@router.get("/{store_id}/preflight")
async def preflight_store(
    slug: str, store_id: uuid.UUID, db: AsyncSession = Depends(get_db)
) -> PreflightResponse:
    dataset = await _dataset_or_404(db, slug)
    store = await store_of(db, dataset, store_id)
    metadata = await _metadata(db, store.id)
    gene_names = None
    if (store.default_view or {}).get("gene"):
        gene_names = await load_gene_names(dataset, store, await _datasource(db, store))
    active = await get_active_store(db, dataset.id)
    fields = await load_fields(db)
    links = await load_bindings_for_stores(db, [active.id, store.id])
    change = store_change_warnings(
        await _metadata(db, active.id), metadata, links[active.id], links[store.id], fields
    )
    if active.id != store.id and (store.default_view or None) != (active.default_view or None):
        change.append("default view differs from the live store's")
    return PreflightResponse(
        explorable_problems=explorable_problems(metadata),
        warnings=default_view_warnings(store.default_view, metadata, gene_names) + change,
        drift=await _value_map_drift(db, dataset, metadata, links[store.id], fields),
    )


@router.post("/{store_id}/activate")
async def activate(
    slug: str, store_id: uuid.UUID, db: AsyncSession = Depends(get_db)
) -> DatasetAdminResponse:
    dataset = await _dataset_or_404(db, slug)
    store = await store_of(db, dataset, store_id)
    metadata = await _metadata(db, store.id)
    if not store.is_active:
        problems = explorable_problems(metadata)
        if problems:
            raise not_explorable(problems)
        try:
            await activate_store(db, dataset, store)
            if metadata is not None:
                await suggest_on_activation(db, dataset, metadata)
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
    return await _dataset_to_admin_response(db, dataset, store, metadata)


@router.delete("/{store_id}", status_code=204)
async def delete_store(
    slug: str, store_id: uuid.UUID, db: AsyncSession = Depends(get_db)
) -> Response:
    dataset = await _dataset_or_404(db, slug)
    store = await store_of(db, dataset, store_id)
    if store.is_active:
        raise HTTPException(status_code=409, detail="Cannot delete the live store")
    metadata = await _metadata(db, store.id)
    if metadata is not None:
        await db.delete(metadata)
        await db.flush()
    await db.exec(
        delete(DatasetFieldBinding).where(DatasetFieldBinding.store_id == store.id)
    )
    await db.delete(store)
    await db.commit()
    return Response(status_code=204)
