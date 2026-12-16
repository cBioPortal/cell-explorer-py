"""Dataset discovery endpoints."""

import uuid
from collections.abc import Mapping, Sequence
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer
from sqlmodel import select

from cell_explorer_api import request_context
from cell_explorer_api.auth.models import User
from cell_explorer_api.auth.bearer import user_or_mcp_caller
from cell_explorer_api.db import get_db
from cell_explorer_api.db.models import (
    Collection,
    Dataset,
    DatasetStore,
    DatasetStoreMetadata,
    Datasource,
)
from cell_explorer_api.schemas.obs import ObsColumnInfo
from cell_explorer_api.services.access import user_can_access
from cell_explorer_api.services.access_report import needs_roles
from cell_explorer_api.services.credentials import (
    CredentialError,
    cookie_domain,
    mint_credentials,
)
from cell_explorer_api.services.dataset_stores import ACTIVE_STORE_JOIN, store_url
from cell_explorer_api.services.descriptors import Descriptors, effective_descriptors
from cell_explorer_api.services.fields import (
    Bindings,
    FieldDef,
    column_tags,
    filter_values,
    load_all_bindings,
    load_fields,
    load_store_bindings,
    resolve_for_dataset,
)

router = APIRouter(tags=["datasets"])


class DatasetCollectionRef(BaseModel):
    slug: str
    name: str
    publication_citation: str | None = None
    publication_url: str | None = None
    license_name: str | None = None
    license_url: str | None = None
    source_url: str | None = None
    attribution_note: str | None = None


def _collection_ref(collection: Collection) -> DatasetCollectionRef:
    return DatasetCollectionRef(
        slug=collection.slug,
        name=collection.name,
        publication_citation=collection.publication_citation,
        publication_url=collection.publication_url,
        license_name=collection.license_name,
        license_url=collection.license_url,
        source_url=collection.source_url,
        attribution_note=collection.attribution_note,
    )


class DatasetMetadataResponse(BaseModel):
    """Harvested store facts. Present only once a harvest has succeeded.

    Deliberately excludes `status` and `error` — error strings can contain the
    datasource's internal_base_url, which must not reach anonymous callers.
    Those live on the admin response instead.
    """

    n_obs: int
    n_vars: int
    zarr_version: int
    obsm_keys: list[str]
    obs_columns: list[ObsColumnInfo]
    var_columns: list[str]
    layers: list[str]
    x_dtype: str | None
    x_encoding: str | None
    descriptors: Descriptors
    fetched_at: datetime


class DatasetResponse(BaseModel):
    slug: str
    name: str
    description: str | None
    is_public: bool
    url: str | None
    chat_enabled: bool
    default_view: dict | None = None
    collection: DatasetCollectionRef | None = None
    metadata: DatasetMetadataResponse | None = None
    # The homepage's filter values: enabled filter key -> values (a bound
    # column's recorded values, or [constant]); filters without values are absent.
    filter_values: dict[str, list[str]]


class DatasetListResponse(BaseModel):
    datasets: list[DatasetResponse]


class DatasetAccessDenied(BaseModel):
    """401/403 body for a private dataset the caller cannot open.

    Names the dataset so the frontend can say what is private rather than just
    that something is. Private dataset names are not secret; only their data is.
    """

    detail: str
    slug: str
    name: str


def _obs_columns_response(
    metadata: DatasetStoreMetadata, tags: Mapping[str, str],
) -> list[ObsColumnInfo]:
    """Describe the stored columns; `tags` maps column name -> filter key.

    Stored data is keyed by the real column name and carries no interpretation.
    The filter tags come from the bindings, resolved at read time, so changing a
    binding takes effect on the next request rather than requiring a re-harvest.

    Falls back to the bare column list for rows harvested before facets existed,
    so an un-refreshed dataset still reports which columns it has.
    """
    facets = metadata.obs_facets or {}
    if not facets:
        return [
            ObsColumnInfo(name=name, dtype="string", facet=tags.get(name))
            for name in metadata.obs_columns or []
        ]
    return [
        ObsColumnInfo(
            name=name,
            dtype=facet.get("dtype", "string"),
            cardinality=facet.get("cardinality"),
            values=facet.get("values"),
            facet=tags.get(name),
        )
        for name, facet in facets.items()
    ]


def _metadata_to_response(
    metadata: DatasetStoreMetadata | None,
    store: DatasetStore,
    tags: Mapping[str, str],
) -> DatasetMetadataResponse | None:
    """Expose metadata only once a harvest has succeeded.

    fetched_at is the marker: it is set only on success, so a row that exists
    solely to record a failure yields None rather than a body of nulls. All
    seven value columns (n_obs, n_vars, zarr_version, obsm_keys, obs_columns,
    var_columns, layers) are checked together because a real harvest
    (store_harvest_result) writes all of them in a single block on success —
    the response type promises all seven are real (the list columns are
    non-optional `list[str]`), so a row missing any of them is not a genuine
    success and must not be served as though it were: doing so would raise a
    ValidationError building the response, a 500 on this unauthenticated
    route.
    """
    if (
        metadata is None
        or metadata.fetched_at is None
        or metadata.n_obs is None
        or metadata.n_vars is None
        or metadata.zarr_version is None
        or metadata.obsm_keys is None
        or metadata.obs_columns is None
        or metadata.var_columns is None
        or metadata.layers is None
    ):
        return None
    return DatasetMetadataResponse(
        n_obs=metadata.n_obs,
        n_vars=metadata.n_vars,
        zarr_version=metadata.zarr_version,
        obsm_keys=metadata.obsm_keys,
        obs_columns=_obs_columns_response(metadata, tags),
        var_columns=metadata.var_columns,
        layers=metadata.layers,
        x_dtype=metadata.x_dtype,
        x_encoding=metadata.x_encoding,
        descriptors=Descriptors(
            **effective_descriptors(metadata.descriptors, store.descriptor_overrides or {})
        ),
        fetched_at=metadata.fetched_at,
    )


def _dataset_to_response(
    dataset: Dataset,
    store: DatasetStore,
    datasource: Datasource,
    metadata: DatasetStoreMetadata | None,
    fields: Sequence[FieldDef],
    bindings: Bindings,
) -> DatasetResponse:
    """Convert a Dataset model to API response; `bindings` are `store`'s rows."""
    url = store_url(datasource, store) if dataset.is_public else None
    # Unserved metadata (no successful harvest) contributes no columns, so such a
    # dataset's filter values come from constants only.
    resolved = resolve_for_dataset(metadata, bindings, fields)
    response = _metadata_to_response(metadata, store, column_tags(resolved, fields))
    if response is None and metadata is not None:
        resolved = resolve_for_dataset(None, bindings, fields)
    return DatasetResponse(
        slug=dataset.slug,
        name=dataset.name,
        description=dataset.description,
        is_public=dataset.is_public,
        url=url,
        chat_enabled=dataset.chat_enabled,
        default_view=store.default_view,
        collection=(
            _collection_ref(dataset.collection)
            if dataset.collection is not None
            else None
        ),
        metadata=response,
        filter_values=filter_values(resolved, fields),
    )


# Catalogue, collection and admin list queries never read the value facts; they can be large.
DEFER_FACTS = (defer(DatasetStoreMetadata.value_facts), defer(DatasetStoreMetadata.uns_facts))


@router.get("/datasets")
async def list_datasets(
    user: User | None = Depends(user_or_mcp_caller),
    db: AsyncSession = Depends(get_db),
) -> DatasetListResponse:
    """List datasets the caller can access."""
    statement = (
        select(Dataset, DatasetStore, Datasource, Collection, DatasetStoreMetadata)
        .join(DatasetStore, ACTIVE_STORE_JOIN)
        .join(Datasource, Datasource.id == DatasetStore.datasource_id)
        .outerjoin(Collection)
        .outerjoin(DatasetStoreMetadata, DatasetStoreMetadata.store_id == DatasetStore.id)
        .order_by(Dataset.created_at, Dataset.id)
        .options(*DEFER_FACTS)
    )
    rows = []
    for dataset, store, datasource, collection, metadata in (await db.exec(statement)).all():
        dataset.collection = collection
        if user_can_access(dataset, user=user):
            rows.append((dataset, store, datasource, metadata))
    fields = await load_fields(db)
    bindings = await load_all_bindings(db, (dataset.id for dataset, *_ in rows))
    return DatasetListResponse(datasets=[
        _dataset_to_response(dataset, store, datasource, metadata, fields, bindings[dataset.id])
        for dataset, store, datasource, metadata in rows
    ])


async def _preview_store(
    db: AsyncSession, dataset: Dataset, store_id: uuid.UUID, user: User | None
) -> tuple[DatasetStore, Datasource, DatasetStoreMetadata | None]:
    """An inactive store to preview, for admins only.

    The admin check comes before the lookup so a non-admin cannot probe which
    store ids exist. A dataset hidden from an MCP caller stays a 404, so the
    store parameter cannot reveal that it exists.
    """
    if user is not None and user.via_mcp and not user_can_access(dataset, user=user):
        raise HTTPException(status_code=404, detail="Dataset not found")
    if user is None or user.via_mcp or "admin" not in user.roles:
        request_context.note_denial("store preview requires admin")
        raise HTTPException(status_code=403, detail="Store preview requires admin")
    row = (
        await db.exec(
            select(DatasetStore, Datasource, DatasetStoreMetadata)
            .join(Datasource, Datasource.id == DatasetStore.datasource_id)
            .outerjoin(DatasetStoreMetadata, DatasetStoreMetadata.store_id == DatasetStore.id)
            .where(DatasetStore.id == store_id, DatasetStore.dataset_id == dataset.id)
        )
    ).first()
    if row is None:
        raise HTTPException(status_code=404, detail="Store not found")
    return row


@router.get(
    "/datasets/{slug}",
    response_model=DatasetResponse,
    responses={401: {"model": DatasetAccessDenied}, 403: {"model": DatasetAccessDenied}},
)
async def get_dataset(
    slug: str,
    request: Request,
    store: uuid.UUID | None = None,
    user: User | None = Depends(user_or_mcp_caller),
    db: AsyncSession = Depends(get_db),
) -> DatasetResponse | JSONResponse:
    """Get a single dataset by slug.

    An inaccessible private dataset is 401 for an anonymous caller and 403 for
    a signed-in one without the role, so the frontend can offer sign-in or a
    request-access contact. With auth disabled nobody can ever open it, so it
    stays 404.
    """
    statement = (
        select(Dataset, DatasetStore, Datasource, Collection, DatasetStoreMetadata)
        .join(DatasetStore, ACTIVE_STORE_JOIN)
        .join(Datasource, Datasource.id == DatasetStore.datasource_id)
        .outerjoin(Collection)
        .outerjoin(DatasetStoreMetadata, DatasetStoreMetadata.store_id == DatasetStore.id)
        .where(Dataset.slug == slug)
        .options(*DEFER_FACTS)
    )
    request_context.note_dataset(slug)  # before the lookup, so a 404 says what was asked for
    result = await db.exec(statement)
    row = result.first()
    if row is None:
        raise HTTPException(status_code=404, detail="Dataset not found")
    dataset, target_store, datasource, collection, metadata = row
    dataset.collection = collection
    if store is not None:
        target_store, datasource, metadata = await _preview_store(db, dataset, store, user)
    if not user_can_access(dataset, user=user):
        if user is not None and user.via_mcp:
            raise HTTPException(status_code=404, detail="Dataset not found")
        if not request.app.state.settings.auth_enabled:
            raise HTTPException(status_code=404, detail="Dataset not found")
        status, detail = (
            (401, "Authentication required") if user is None else (403, "Insufficient permissions")
        )
        request_context.note_denial("not signed in" if user is None else f"private: {needs_roles(dataset)}")
        body = DatasetAccessDenied(detail=detail, slug=dataset.slug, name=dataset.name)
        return JSONResponse(status_code=status, content=body.model_dump())
    return _dataset_to_response(
        dataset, target_store, datasource, metadata,
        await load_fields(db), await load_store_bindings(db, target_store.id),
    )


def _set_signed_cookies(
    response: Response, credential: dict, datasource: Datasource, path: str
) -> dict:
    """Put CloudFront signed cookies in the browser's jar for the CDN host.

    zarrstore fires hundreds of chunk requests straight at CloudFront and cannot
    attach credentials to each one, so the cookies must already be there. Path
    is the dataset's own prefix with a trailing slash: each private dataset gets
    its own cookie triple, and a sibling store whose name merely starts with this
    one's does not receive it. The values are then dropped from the body, since
    HttpOnly means nothing if script can read them there.

    Without a configured cookie domain the credential is returned unchanged: a
    host-only cookie on the API's host would never reach the CDN.
    """
    domain = cookie_domain(datasource)
    if domain is None:
        return credential

    expires_at = datetime.fromisoformat(credential["expires_at"])
    max_age = max(0, int((expires_at - datetime.now(timezone.utc)).total_seconds()))
    cookie_path = "/" + path.strip("/") + "/"
    for name, value in credential["cookies"].items():
        response.set_cookie(
            name,
            value,
            max_age=max_age,
            path=cookie_path,
            domain=domain,
            secure=True,
            httponly=True,
            samesite="lax",
        )
    return {k: v for k, v in credential.items() if k != "cookies"}


@router.post("/datasets/{slug}/access")
async def access_dataset(
    slug: str,
    request: Request,
    response: Response,
    store: uuid.UUID | None = None,
    user: User | None = Depends(user_or_mcp_caller),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Get access credentials for a dataset."""
    request_context.note_dataset(slug)  # before the lookup, so a 404 says what was asked for
    statement = (
        select(Dataset, DatasetStore, Datasource)
        .join(DatasetStore, ACTIVE_STORE_JOIN)
        .join(Datasource, Datasource.id == DatasetStore.datasource_id)
        .where(Dataset.slug == slug)
    )
    result = await db.exec(statement)
    row = result.first()
    if row is None:
        raise HTTPException(status_code=404, detail="Dataset not found")

    dataset, target_store, datasource = row
    if store is not None:
        target_store, datasource, _ = await _preview_store(db, dataset, store, user)

    if dataset.is_public:
        return {
            "url": store_url(datasource, target_store),
            "credential_type": "public",
        }

    # Private dataset — require auth. Hidden from MCP callers as nonexistent.
    if user is not None and user.via_mcp and not user_can_access(dataset, user=user):
        raise HTTPException(status_code=404, detail="Dataset not found")
    if user is None:
        # Same rule as get_dataset: with auth disabled there is no sign-in to offer.
        if not request.app.state.settings.auth_enabled:
            raise HTTPException(status_code=404, detail="Dataset not found")
        request_context.note_denial("not signed in")
        raise HTTPException(status_code=401, detail="Authentication required")

    if not user_can_access(dataset, user=user):
        request_context.note_denial(f"private: {needs_roles(dataset)}")
        raise HTTPException(status_code=403, detail="Insufficient permissions")

    try:
        credential = mint_credentials(datasource, target_store.path)
    except CredentialError as e:
        raise HTTPException(status_code=503, detail=str(e))

    if credential["credential_type"] == "signed_cookies":
        credential = _set_signed_cookies(response, credential, datasource, target_store.path)
    return credential
