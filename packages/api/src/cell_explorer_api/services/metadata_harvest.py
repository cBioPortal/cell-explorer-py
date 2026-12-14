"""Fetch metadata for one of a dataset's zarr stores and persist it.

Never raises. Every failure — unreachable store, un-mintable credentials, a
store that is not AnnData — becomes a recorded error so the catalog write that
triggered the harvest still succeeds.
"""

import time
import uuid
from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select
from zarr_access import ZarrStore
import structlog

from cell_explorer_api.db.models import (
    Dataset,
    DatasetStore,
    DatasetStoreMetadata,
    Datasource,
    utcnow,
)
from cell_explorer_api.services.credentials import credential_to_headers, mint_credentials
from cell_explorer_api.services.store_metadata import StoreMetadata, extract_store_metadata

log = structlog.get_logger(__name__)

# Truncated so a verbose upstream traceback cannot bloat the row.
MAX_ERROR_LENGTH = 500


@dataclass(frozen=True)
class HarvestOutcome:
    status: str  # "ok" | "error"
    metadata: StoreMetadata | None = None
    error: str | None = None


async def harvest_store_metadata(
    dataset: Dataset, store: DatasetStore, datasource: Datasource
) -> HarvestOutcome:
    """Fetch metadata for one store of `dataset`. Never raises.

    `dataset` supplies access (is_public) and the log label; the URL and the
    credentials come from the store's path.
    """
    # fetch_base_url, not base_url: the API and the browser have different
    # network views of a datasource (docker-compose maps zarr-server to a host
    # port the API container cannot reach). The credential token is signed for
    # the store path, not the URL, so it works either way.
    url = f"{datasource.fetch_base_url}/{store.path}"

    if dataset.is_public:
        headers: dict[str, str] = {}
    else:
        try:
            headers = credential_to_headers(mint_credentials(datasource, store.path))
        except Exception as exc:
            # Broad on purpose: mint_credentials/credential_to_headers can raise
            # more than CredentialError (e.g. OSError reading a corrupt/unreadable
            # HTTP_TOKEN private key file, jwt.exceptions.InvalidKeyError for bad
            # PEM contents). Every un-mintable-credential failure must become a
            # recorded error, never propagate.
            log.warning("harvest.credential_mint_failed", ds=dataset.slug, error=str(exc))
            message = f"{type(exc).__name__}: {exc}"
            return HarvestOutcome(status="error", error=message[:MAX_ERROR_LENGTH])

    try:
        zarr_store = await ZarrStore.open(url, headers=headers)
        metadata = await extract_store_metadata(zarr_store, url, ds=dataset.slug)
    except Exception as exc:
        log.warning("harvest.open_failed", ds=dataset.slug, error=str(exc))
        message = f"{type(exc).__name__}: {exc}"
        return HarvestOutcome(status="error", error=message[:MAX_ERROR_LENGTH])

    return HarvestOutcome(status="ok", metadata=metadata)


async def store_harvest_result(
    db: AsyncSession,
    store_id: uuid.UUID,
    outcome: HarvestOutcome,
) -> DatasetStoreMetadata:
    """Upsert the outcome for one store.

    A success overwrites everything and clears the error. A failure updates
    only the bookkeeping columns, so a transient outage does not blank counts
    already being served. The retained values always describe this same
    store: pointing a dataset at a different path switches to a different
    store, with its own row.
    """
    result = await db.exec(
        select(DatasetStoreMetadata).where(DatasetStoreMetadata.store_id == store_id)
    )
    row = result.first()
    if row is None:
        row = DatasetStoreMetadata(store_id=store_id)

    now = utcnow()
    row.last_attempt_at = now
    row.status = outcome.status

    if outcome.status == "ok" and outcome.metadata is not None:
        md = outcome.metadata
        row.n_obs = md.n_obs
        row.n_vars = md.n_vars
        row.zarr_version = md.zarr_version
        row.obsm_keys = list(md.obsm_keys)
        row.obsm_ncols = dict(md.obsm_ncols)
        row.obs_columns = list(md.obs_columns)
        row.var_columns = list(md.var_columns)
        row.obs_facets = {
            name: {
                "dtype": facet.dtype,
                "cardinality": facet.cardinality,
                "values": list(facet.values) if facet.values is not None else None,
            }
            for name, facet in md.obs_facets.items()
        }
        row.layers = list(md.layers)
        row.x_dtype = md.x_dtype
        row.x_encoding = md.x_encoding
        row.strata = md.strata
        row.descriptors = dict(md.descriptors)
        row.fetched_at = now
        row.error = None
    else:
        row.error = outcome.error

    db.add(row)
    return row


async def harvest_and_store(
    db: AsyncSession,
    dataset: Dataset,
    store: DatasetStore,
    datasource: Datasource,
) -> DatasetStoreMetadata:
    """Harvest one store and persist the result. Does not commit."""
    started = time.monotonic()
    outcome = await harvest_store_metadata(dataset, store, datasource)
    ms = round((time.monotonic() - started) * 1000)
    if outcome.status == "ok":
        log.info("harvest.ok", ds=dataset.slug, store=store.path, ms=ms)
    else:
        log.warning("harvest.failed", ds=dataset.slug, store=store.path, error=outcome.error)
    return await store_harvest_result(db, store.id, outcome)
