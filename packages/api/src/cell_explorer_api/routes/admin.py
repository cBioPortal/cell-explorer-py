"""Admin CRUD endpoints for datasources and datasets."""

import uuid
from collections import Counter
from collections.abc import Sequence
from datetime import datetime, timedelta, timezone
from urllib.parse import urlparse

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, field_validator
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from cell_explorer_api.auth.admin import AdminActor, require_admin
from cell_explorer_api.db import get_db
from cell_explorer_api.db.models import (
    DATASOURCE_TYPE_DESCRIPTIONS,
    Collection,
    Dataset,
    DatasetStore,
    DatasetStoreMetadata,
    Datasource,
    DatasourceType,
    utcnow,
)
from cell_explorer_api.db.oauth_models import McpResource
from cell_explorer_api.routes.datasets import _obs_columns_response
from cell_explorer_api.schemas.obs import ObsColumnInfo
from cell_explorer_api.services import oauth_store, users
from cell_explorer_api.services.dataset_stores import (
    ACTIVE_STORE_JOIN,
    activate_store,
    add_store,
    get_active_store,
)
from cell_explorer_api.services.default_view import DefaultViewError, validate_default_view
from cell_explorer_api.services.facets import (
    FacetDefinition,
    FacetMappingError,
    column_facts,
    load_filters,
    resolve_dataset_facets,
    validate_facet_columns,
)
from cell_explorer_api.services.metadata_harvest import harvest_and_store
from cell_explorer_api.services.store_checks import explorable_problems, not_explorable

router = APIRouter(prefix="/admin", tags=["admin"], dependencies=[Depends(require_admin)])


# --- Datasource schemas ---


class DatasourceCreate(BaseModel):
    name: str
    type: DatasourceType
    base_url: str
    internal_base_url: str | None = None
    credential_ref: str | None = None


class DatasourceUpdate(BaseModel):
    name: str | None = None
    base_url: str | None = None
    internal_base_url: str | None = None
    credential_ref: str | None = None


class DatasourceResponse(BaseModel):
    id: str
    name: str
    type: DatasourceType
    type_description: str
    base_url: str
    internal_base_url: str | None
    credential_ref: str | None


class DatasourceListResponse(BaseModel):
    datasources: list[DatasourceResponse]


# --- Collection schemas ---


class CollectionCreate(BaseModel):
    name: str
    slug: str
    description: str | None = None
    publication_url: str | None = None
    publication_citation: str | None = None
    license_name: str | None = None
    license_url: str | None = None
    source_url: str | None = None
    attribution_note: str | None = None


class CollectionUpdate(BaseModel):
    name: str | None = None
    slug: str | None = None
    description: str | None = None
    publication_url: str | None = None
    publication_citation: str | None = None
    license_name: str | None = None
    license_url: str | None = None
    source_url: str | None = None
    attribution_note: str | None = None


class CollectionAdminResponse(BaseModel):
    id: str
    name: str
    slug: str
    description: str | None
    publication_url: str | None
    publication_citation: str | None
    license_name: str | None
    license_url: str | None
    source_url: str | None
    attribution_note: str | None


class CollectionAdminListResponse(BaseModel):
    collections: list[CollectionAdminResponse]


# --- Dataset schemas ---


class DatasetCreate(BaseModel):
    datasource_id: str
    collection_id: str | None = None
    name: str
    slug: str
    path: str
    description: str | None = None
    is_public: bool = False
    required_roles: list[str] = []
    prompt_addendum: str | None = None
    default_view: dict | None = None
    chat_enabled: bool = False
    # Signed-out visitors may chat (also needs chat_enabled and is_public).
    anonymous_chat: bool = False
    # MCP clients may read this dataset when it is private (roles still apply).
    mcp_enabled: bool = False


class DatasetUpdate(BaseModel):
    name: str | None = None
    path: str | None = None
    description: str | None = None
    is_public: bool | None = None
    required_roles: list[str] | None = None
    prompt_addendum: str | None = None
    default_view: dict | None = None
    chat_enabled: bool | None = None
    anonymous_chat: bool | None = None
    mcp_enabled: bool | None = None
    collection_id: str | None = None
    # Whole-object replacement: filter key -> obs column, or None for "no column".
    facet_columns: dict[str, str | None] | None = None


class StrataTableSummary(BaseModel):
    axes: list[str]
    n_strata: int


class CoarseStrataTableSummary(StrataTableSummary):
    slug: str


class StrataSummary(BaseModel):
    schema_version: str | None
    atomic: StrataTableSummary | None
    coarse: list[CoarseStrataTableSummary]


class DatasetMetadataAdminResponse(BaseModel):
    """Harvested store metadata, including harvest bookkeeping.

    Admin-only: `error` can contain the datasource's internal_base_url.
    """

    n_obs: int | None
    n_vars: int | None
    zarr_version: int | None
    obsm_keys: list[str]
    obs_columns: list[ObsColumnInfo]
    var_columns: list[str]
    layers: list[str]
    x_dtype: str | None
    x_encoding: str | None
    strata: StrataSummary | None = None
    fetched_at: datetime | None
    last_attempt_at: datetime
    status: str
    error: str | None


class DatasetAdminResponse(BaseModel):
    id: str
    datasource_id: str
    collection_id: str | None
    name: str
    slug: str
    path: str
    description: str | None
    is_public: bool
    required_roles: list[str]
    prompt_addendum: str | None
    default_view: dict | None
    chat_enabled: bool
    anonymous_chat: bool
    mcp_enabled: bool
    facet_columns: dict[str, str | None]
    metadata: DatasetMetadataAdminResponse | None = None


class DatasetAdminListResponse(BaseModel):
    datasets: list[DatasetAdminResponse]


class BulkRefreshRequest(BaseModel):
    only_stale: bool = True
    older_than_hours: int | None = None


class RefreshResult(BaseModel):
    slug: str
    status: str
    error: str | None = None


class BulkRefreshResponse(BaseModel):
    refreshed: int
    results: list[RefreshResult]


# --- Facet schemas ---


class UnmappedColumn(BaseModel):
    name: str
    dataset_count: int


class UnmappedFacetsResponse(BaseModel):
    columns: list[UnmappedColumn]


class FacetDefinitionResponse(BaseModel):
    key: str
    label: str
    order: int
    canonical: str
    suggested: list[str]


class FacetDefinitionListResponse(BaseModel):
    facets: list[FacetDefinitionResponse]


DEFAULT_STALE_HOURS = 24


async def _store_metadata(db: AsyncSession, store_id: uuid.UUID) -> DatasetStoreMetadata | None:
    return (
        await db.exec(
            select(DatasetStoreMetadata).where(DatasetStoreMetadata.store_id == store_id)
        )
    ).first()


def _metadata_response(
    metadata: DatasetStoreMetadata | None,
    dataset: Dataset,
    definitions: Sequence[FacetDefinition],
) -> DatasetMetadataAdminResponse | None:
    if metadata is None:
        return None
    return DatasetMetadataAdminResponse(
        n_obs=metadata.n_obs,
        n_vars=metadata.n_vars,
        zarr_version=metadata.zarr_version,
        obsm_keys=metadata.obsm_keys,
        obs_columns=_obs_columns_response(metadata, dataset.facet_columns, definitions),
        var_columns=metadata.var_columns,
        layers=metadata.layers,
        x_dtype=metadata.x_dtype,
        x_encoding=metadata.x_encoding,
        strata=metadata.strata,
        fetched_at=metadata.fetched_at,
        last_attempt_at=metadata.last_attempt_at,
        status=metadata.status,
        error=metadata.error,
    )


def _dataset_to_admin_response(
    dataset: Dataset,
    store: DatasetStore,
    metadata: DatasetStoreMetadata | None,
    definitions: Sequence[FacetDefinition],
) -> DatasetAdminResponse:
    return DatasetAdminResponse(
        id=str(dataset.id),
        datasource_id=str(store.datasource_id),
        collection_id=str(dataset.collection_id) if dataset.collection_id else None,
        name=dataset.name,
        slug=dataset.slug,
        path=store.path,
        description=dataset.description,
        is_public=dataset.is_public,
        required_roles=dataset.required_roles,
        prompt_addendum=dataset.prompt_addendum,
        default_view=dataset.default_view,
        chat_enabled=dataset.chat_enabled,
        anonymous_chat=dataset.anonymous_chat,
        mcp_enabled=dataset.mcp_enabled,
        facet_columns=dict(dataset.facet_columns or {}),
        metadata=_metadata_response(metadata, dataset, definitions),
    )


# --- Datasource routes ---


async def _get_datasource_or_404(datasource_id: str, db: AsyncSession) -> Datasource:
    try:
        ds_uuid = uuid.UUID(datasource_id)
    except ValueError:
        raise HTTPException(status_code=404, detail="Datasource not found")
    ds = await db.get(Datasource, ds_uuid)
    if ds is None:
        raise HTTPException(status_code=404, detail="Datasource not found")
    return ds


def _datasource_response(ds: Datasource) -> DatasourceResponse:
    return DatasourceResponse(
        id=str(ds.id),
        name=ds.name,
        type=ds.type,
        type_description=DATASOURCE_TYPE_DESCRIPTIONS[ds.type],
        base_url=ds.base_url,
        internal_base_url=ds.internal_base_url,
        credential_ref=ds.credential_ref,
    )


@router.post("/datasources", status_code=201)
async def create_datasource(
    payload: DatasourceCreate,
    db: AsyncSession = Depends(get_db),
) -> DatasourceResponse:
    ds = Datasource(**payload.model_dump())
    db.add(ds)
    await db.commit()
    await db.refresh(ds)
    return _datasource_response(ds)


@router.get("/datasources")
async def list_datasources(
    db: AsyncSession = Depends(get_db),
) -> DatasourceListResponse:
    result = await db.exec(select(Datasource).order_by(Datasource.created_at, Datasource.id))
    return DatasourceListResponse(datasources=[_datasource_response(ds) for ds in result.all()])


@router.put("/datasources/{datasource_id}")
async def update_datasource(
    datasource_id: str,
    payload: DatasourceUpdate,
    db: AsyncSession = Depends(get_db),
) -> DatasourceResponse:
    ds = await _get_datasource_or_404(datasource_id, db)
    updates = payload.model_dump(exclude_unset=True)
    for key, value in updates.items():
        setattr(ds, key, value)
    ds.updated_at = utcnow()
    db.add(ds)
    await db.commit()
    await db.refresh(ds)
    return _datasource_response(ds)


@router.delete("/datasources/{datasource_id}", status_code=204)
async def delete_datasource(
    datasource_id: str,
    db: AsyncSession = Depends(get_db),
) -> Response:
    ds = await _get_datasource_or_404(datasource_id, db)
    # Stores can't exist without a datasource, so refuse rather than orphan or cascade.
    in_use = (
        await db.exec(
            select(func.count()).select_from(DatasetStore).where(DatasetStore.datasource_id == ds.id)
        )
    ).one()
    if in_use:
        noun = "store" if in_use == 1 else "stores"
        raise HTTPException(status_code=409, detail=f"Datasource still has {in_use} {noun}")
    await db.delete(ds)
    await db.commit()
    return Response(status_code=204)


# --- Facet routes ---


@router.get("/facets/unmapped")
async def list_unmapped_columns(
    db: AsyncSession = Depends(get_db),
) -> UnmappedFacetsResponse:
    """Obs columns the dataset's resolver did not tag, most common first.

    Includes a canonical column displaced by an override or ineligible. An
    untagged column is a dataset possibly missing a filter it should have;
    surfacing it turns "set a mapping" into a decision someone can make.
    """
    rows = (
        await db.exec(
            select(Dataset, DatasetStoreMetadata)
            .join(DatasetStore, ACTIVE_STORE_JOIN)
            .join(DatasetStoreMetadata, DatasetStoreMetadata.store_id == DatasetStore.id)
        )
    ).all()
    definitions = await load_filters(db, enabled_only=True)
    counts: Counter[str] = Counter()
    for dataset, row in rows:
        facets = row.obs_facets or {}
        tagged = resolve_dataset_facets(
            column_facts(facets), dataset.facet_columns, definitions,
        )
        for name in facets:
            if name not in tagged:
                counts[name] += 1
    return UnmappedFacetsResponse(
        columns=[UnmappedColumn(name=n, dataset_count=c) for n, c in counts.most_common()]
    )


@router.get("/facets/definitions")
async def list_facet_definitions(
    db: AsyncSession = Depends(get_db),
) -> FacetDefinitionListResponse:
    """The enabled filters, in sidebar order."""
    return FacetDefinitionListResponse(
        facets=[
            FacetDefinitionResponse(
                key=f.key,
                label=f.label,
                order=f.order,
                canonical=f.canonical,
                suggested=list(f.suggested),
            )
            for f in await load_filters(db, enabled_only=True)
        ]
    )


# --- Dataset routes ---


@router.get("/datasets")
async def list_datasets_admin(
    db: AsyncSession = Depends(get_db),
) -> DatasetAdminListResponse:
    statement = (
        select(Dataset, DatasetStore, DatasetStoreMetadata)
        .join(DatasetStore, ACTIVE_STORE_JOIN)
        .outerjoin(DatasetStoreMetadata, DatasetStoreMetadata.store_id == DatasetStore.id)
        .order_by(Dataset.created_at, Dataset.id)
    )
    result = await db.exec(statement)
    definitions = await load_filters(db, enabled_only=True)
    return DatasetAdminListResponse(
        datasets=[_dataset_to_admin_response(d, s, m, definitions) for d, s, m in result.all()]
    )


@router.post("/datasets", status_code=201)
async def create_dataset(
    payload: DatasetCreate,
    db: AsyncSession = Depends(get_db),
) -> DatasetAdminResponse:
    data = payload.model_dump()
    try:
        data["datasource_id"] = uuid.UUID(data["datasource_id"])
    except ValueError:
        raise HTTPException(status_code=422, detail="Invalid datasource_id format")
    if data.get("collection_id") is not None:
        try:
            data["collection_id"] = uuid.UUID(data["collection_id"])
        except ValueError:
            raise HTTPException(status_code=422, detail="Invalid collection_id format")
    if data.get("default_view") is not None:
        try:
            data["default_view"] = validate_default_view(data["default_view"])
        except DefaultViewError as exc:
            raise HTTPException(status_code=422, detail=f"invalid default_view: {exc}")
    dataset = Dataset(**data)
    db.add(dataset)
    try:
        await db.flush()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(status_code=409, detail="Dataset with this slug already exists")
    store = await add_store(
        db, dataset, datasource_id=dataset.datasource_id, path=dataset.path
    )
    await activate_store(db, dataset, store)
    await db.commit()
    await db.refresh(dataset)
    await db.refresh(store)

    # Best-effort: a store that cannot be read must not fail the catalog write.
    datasource = (
        await db.exec(select(Datasource).where(Datasource.id == store.datasource_id))
    ).one()
    metadata = await harvest_and_store(db, dataset, store, datasource)
    await db.commit()
    # commit() expires every object in the session, dataset included — refresh
    # it too, or the response build below triggers an implicit lazy-load that
    # raises MissingGreenlet under the async driver.
    await db.refresh(dataset)
    await db.refresh(store)
    await db.refresh(metadata)

    definitions = await load_filters(db, enabled_only=True)
    return _dataset_to_admin_response(dataset, store, metadata, definitions)


@router.post("/datasets/metadata/refresh")
async def refresh_all_dataset_metadata(
    payload: BulkRefreshRequest,
    db: AsyncSession = Depends(get_db),
) -> BulkRefreshResponse:
    """Re-harvest the active store of every dataset, or only the stale ones.

    Sequential by design: catalogs hold dozens of datasets, and serial
    execution keeps the report ordered and datasource load predictable. This is
    also the endpoint a scheduled job calls for periodic refresh.
    """
    cutoff_hours = (
        payload.older_than_hours if payload.older_than_hours is not None else DEFAULT_STALE_HOURS
    )
    cutoff = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(hours=cutoff_hours)

    statement = (
        select(Dataset, DatasetStore, Datasource, DatasetStoreMetadata)
        .join(DatasetStore, ACTIVE_STORE_JOIN)
        .join(Datasource, Datasource.id == DatasetStore.datasource_id)
        .outerjoin(DatasetStoreMetadata, DatasetStoreMetadata.store_id == DatasetStore.id)
    )
    rows = (await db.exec(statement)).all()

    results: list[RefreshResult] = []
    for dataset, store, datasource, metadata in rows:
        # Every object from the bulk `rows` fetch above may have been expired
        # by a *previous* iteration's commit (below) — refresh before touching
        # any attribute, or an access on an expired object triggers an
        # implicit lazy-load that raises MissingGreenlet under the async
        # driver (see the same pattern elsewhere in this file).
        await db.refresh(dataset)
        await db.refresh(store)
        await db.refresh(datasource)
        if metadata is not None:
            await db.refresh(metadata)

        if payload.only_stale:
            # Never successfully harvested, or the last success is old.
            fresh = metadata is not None and metadata.fetched_at is not None and metadata.fetched_at > cutoff
            if fresh:
                continue
        row = await harvest_and_store(db, dataset, store, datasource)
        results.append(RefreshResult(slug=dataset.slug, status=row.status, error=row.error))
        # Commit after each dataset, not once at the end: a sweep spans dozens
        # of sequential harvests, and a gateway timeout or client disconnect
        # partway through must not discard the work already completed. The
        # result is read into `results` above first, since commit() expires
        # `row` and a later attribute access would need an implicit lazy-load
        # that raises MissingGreenlet under the async driver.
        await db.commit()

    return BulkRefreshResponse(refreshed=len(results), results=results)


@router.post("/datasets/{slug}/metadata/refresh")
async def refresh_dataset_metadata(
    slug: str,
    db: AsyncSession = Depends(get_db),
) -> DatasetAdminResponse:
    """Re-harvest the active store of one dataset."""
    statement = (
        select(Dataset, DatasetStore, Datasource)
        .join(DatasetStore, ACTIVE_STORE_JOIN)
        .join(Datasource, Datasource.id == DatasetStore.datasource_id)
        .where(Dataset.slug == slug)
    )
    row = (await db.exec(statement)).first()
    if row is None:
        raise HTTPException(status_code=404, detail="Dataset not found")
    dataset, store, datasource = row

    metadata = await harvest_and_store(db, dataset, store, datasource)
    await db.commit()
    # commit() expires every object in the session, dataset included — refresh
    # it too, or the response build below triggers an implicit lazy-load that
    # raises MissingGreenlet under the async driver (see create_dataset above).
    await db.refresh(dataset)
    await db.refresh(store)
    await db.refresh(metadata)
    definitions = await load_filters(db, enabled_only=True)
    return _dataset_to_admin_response(dataset, store, metadata, definitions)


@router.put("/datasets/{slug}")
async def update_dataset(
    slug: str,
    payload: DatasetUpdate,
    db: AsyncSession = Depends(get_db),
) -> DatasetAdminResponse:
    result = await db.exec(select(Dataset).where(Dataset.slug == slug))
    dataset = result.first()
    if dataset is None:
        raise HTTPException(status_code=404, detail="Dataset not found")
    updates = payload.model_dump(exclude_unset=True)
    if updates.get("collection_id") is not None:
        try:
            updates["collection_id"] = uuid.UUID(updates["collection_id"])
        except ValueError:
            raise HTTPException(status_code=422, detail="Invalid collection_id format")
    if updates.get("default_view") is not None:
        try:
            updates["default_view"] = validate_default_view(updates["default_view"])
        except DefaultViewError as exc:
            raise HTTPException(status_code=422, detail=f"invalid default_view: {exc}")
    if "facet_columns" in updates and updates["facet_columns"] is None:
        raise HTTPException(status_code=422, detail="facet_columns must be an object")
    # Every filter, on or off: validation needs the turned-off ones, tagging does not.
    definitions_all = await load_filters(db, enabled_only=False)
    definitions = tuple(d for d in definitions_all if d.enabled)
    store = await get_active_store(db, dataset.id)
    if updates.get("facet_columns") is not None:
        metadata_row = await _store_metadata(db, store.id)
        try:
            updates["facet_columns"] = validate_facet_columns(
                updates["facet_columns"],
                metadata_row.obs_facets if metadata_row else None,
                definitions_all,
                dataset.facet_columns or {},
            )
        except FacetMappingError as exc:
            raise HTTPException(status_code=422, detail=str(exc))
    # The path is not a dataset field to set: a new path means a different
    # store, so it switches the active store instead.
    new_path = updates.pop("path", None)
    if new_path is not None and new_path != store.path:
        datasource = (
            await db.exec(select(Datasource).where(Datasource.id == store.datasource_id))
        ).one()
        target = (
            await db.exec(
                select(DatasetStore).where(
                    DatasetStore.dataset_id == dataset.id,
                    DatasetStore.datasource_id == store.datasource_id,
                    DatasetStore.path == new_path,
                )
            )
        ).first()
        if target is None:
            target = await add_store(
                db, dataset, datasource_id=store.datasource_id, path=new_path
            )
            # Commit before the network harvest so SQLite's write lock is not
            # held across it.
            await db.commit()
            for row in (dataset, datasource, store, target):
                await db.refresh(row)
        # Always re-harvest the store switched to: a reused store's row may be
        # old, or only a record of a failed attempt.
        target_metadata = await harvest_and_store(db, dataset, target, datasource)
        problems = explorable_problems(target_metadata)
        # The store is kept, inactive, even when it is refused.
        await db.commit()
        if problems:
            raise not_explorable(problems)
        await db.refresh(dataset)
        await db.refresh(target)
        await activate_store(db, dataset, target)
        store = target

    for key, value in updates.items():
        setattr(dataset, key, value)
    dataset.updated_at = utcnow()
    db.add(dataset)
    await db.commit()
    await db.refresh(dataset)
    await db.refresh(store)
    metadata = await _store_metadata(db, store.id)
    return _dataset_to_admin_response(dataset, store, metadata, definitions)


@router.delete("/datasets/{slug}", status_code=204)
async def delete_dataset(
    slug: str,
    db: AsyncSession = Depends(get_db),
) -> Response:
    result = await db.exec(select(Dataset).where(Dataset.slug == slug))
    dataset = result.first()
    if dataset is None:
        raise HTTPException(status_code=404, detail="Dataset not found")
    await db.delete(dataset)
    await db.commit()
    return Response(status_code=204)


# --- Collection routes ---


def _collection_to_response(collection: Collection) -> CollectionAdminResponse:
    return CollectionAdminResponse(
        id=str(collection.id),
        name=collection.name,
        slug=collection.slug,
        description=collection.description,
        publication_url=collection.publication_url,
        publication_citation=collection.publication_citation,
        license_name=collection.license_name,
        license_url=collection.license_url,
        source_url=collection.source_url,
        attribution_note=collection.attribution_note,
    )


async def _get_collection_or_404(slug: str, db: AsyncSession) -> Collection:
    result = await db.exec(select(Collection).where(Collection.slug == slug))
    collection = result.first()
    if collection is None:
        raise HTTPException(status_code=404, detail="Collection not found")
    return collection


@router.post("/collections", status_code=201)
async def create_collection(
    payload: CollectionCreate,
    db: AsyncSession = Depends(get_db),
) -> CollectionAdminResponse:
    collection = Collection(**payload.model_dump())
    db.add(collection)
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(status_code=409, detail="Collection slug already exists")
    await db.refresh(collection)
    return _collection_to_response(collection)


@router.get("/collections")
async def list_collections_admin(
    db: AsyncSession = Depends(get_db),
) -> CollectionAdminListResponse:
    result = await db.exec(select(Collection).order_by(Collection.created_at, Collection.id))
    return CollectionAdminListResponse(
        collections=[_collection_to_response(c) for c in result.all()]
    )


@router.put("/collections/{slug}")
async def update_collection(
    slug: str,
    payload: CollectionUpdate,
    db: AsyncSession = Depends(get_db),
) -> CollectionAdminResponse:
    collection = await _get_collection_or_404(slug, db)
    for key, value in payload.model_dump(exclude_unset=True).items():
        setattr(collection, key, value)
    collection.updated_at = utcnow()
    db.add(collection)
    await db.commit()
    await db.refresh(collection)
    return _collection_to_response(collection)


@router.delete("/collections/{slug}", status_code=204)
async def delete_collection(
    slug: str,
    db: AsyncSession = Depends(get_db),
) -> Response:
    collection = await _get_collection_or_404(slug, db)
    # Datasets survive: collection_id is ondelete="SET NULL".
    await db.delete(collection)
    await db.commit()
    return Response(status_code=204)


# --- MCP resources and OAuth connections ---

_LOCAL_HOSTS = {"localhost", "127.0.0.1"}


class McpResourceCreate(BaseModel):
    url: str
    name: str

    @field_validator("url")
    @classmethod
    def _absolute_https(cls, v: str) -> str:
        try:
            parts = urlparse(v)
            host = parts.hostname
        except ValueError as exc:
            raise ValueError("url must be an absolute https URL") from exc
        if not host or not (
            parts.scheme == "https" or (parts.scheme == "http" and host in _LOCAL_HOSTS)
        ):
            raise ValueError("url must be an absolute https URL (http only for localhost)")
        return v


class McpResourceCreated(BaseModel):
    id: str
    url: str
    name: str
    key: str


class McpResourceResponse(BaseModel):
    id: str
    url: str
    name: str
    created_at: datetime
    revoked_at: datetime | None


class McpResourceListResponse(BaseModel):
    mcp_resources: list[McpResourceResponse]


class GrantsRevokedResponse(BaseModel):
    revoked: int


@router.post("/mcp-resources", status_code=201)
async def create_mcp_resource(
    body: McpResourceCreate, db: AsyncSession = Depends(get_db)
) -> McpResourceCreated:
    """Register an MCP server. The key is returned here once and never again."""
    existing = await oauth_store.find_mcp_resource_by_url(db, body.url)
    if existing is not None:
        if existing.revoked_at is None:
            raise HTTPException(409, "An MCP resource with this URL already exists")
        key, resource = await oauth_store.rotate_mcp_resource_key(db, existing, name=body.name)
    else:
        try:
            key, resource = await oauth_store.create_mcp_resource(db, url=body.url, name=body.name)
        except IntegrityError:
            await db.rollback()
            raise HTTPException(409, "An MCP resource with this URL already exists")
    return McpResourceCreated(id=str(resource.id), url=resource.url, name=resource.name, key=key)


@router.get("/mcp-resources")
async def list_mcp_resources(db: AsyncSession = Depends(get_db)) -> McpResourceListResponse:
    result = await db.exec(select(McpResource).order_by(McpResource.created_at))
    return McpResourceListResponse(
        mcp_resources=[
            McpResourceResponse(
                id=str(r.id), url=r.url, name=r.name, created_at=r.created_at, revoked_at=r.revoked_at
            )
            for r in result.all()
        ]
    )


@router.delete("/mcp-resources/{resource_id}", status_code=204)
async def revoke_mcp_resource(resource_id: uuid.UUID, db: AsyncSession = Depends(get_db)) -> Response:
    resource = await db.get(McpResource, resource_id)
    if resource is None:
        raise HTTPException(404, "MCP resource not found")
    if resource.revoked_at is None:
        resource.revoked_at = utcnow()
        db.add(resource)
        await db.commit()
    return Response(status_code=204)


@router.delete("/oauth/grants/{user_sub}")
async def revoke_user_grants(
    user_sub: str,
    request: Request,
    actor: AdminActor = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> GrantsRevokedResponse:
    """End all of a user's MCP connections; their tokens stop working at once.

    Superseded by ``POST /admin/users/{id}/revoke-mcp``. A stored user's revocation
    is audited; a subject with no users row has nothing to audit against.
    """
    issuer = request.app.state.settings.resolved_issuer
    account = await users._find_account(db, issuer, user_sub) if issuer else None
    if account is not None:
        return GrantsRevokedResponse(revoked=await users.revoke_mcp(db, actor, account.id))
    return GrantsRevokedResponse(revoked=await oauth_store.revoke_user_grants(db, user_sub))
