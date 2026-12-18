"""Fetch metadata for one of a dataset's zarr stores and persist it.

Never raises. Every failure — unreachable store, un-mintable credentials, a
store that is not AnnData — becomes a recorded error so the catalog write that
triggered the harvest still succeeds.
"""

import time
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace

from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select
from zarr_access import ZarrStore
import structlog

from cell_explorer_api.db.models import (
    Dataset,
    DatasetStore,
    DatasetStoreMetadata,
    DatasetValueMap,
    Datasource,
    utcnow,
)
from cell_explorer_api.services.credentials import credential_to_headers, mint_credentials
from cell_explorer_api.services.fields import (
    ColumnFacts,
    FieldDef,
    load_fields,
    load_store_bindings,
    load_store_id_columns,
    resolve_bindings,
    resolve_for_dataset,
)
from cell_explorer_api.services.store_metadata import (
    StoreMetadata,
    extract_store_metadata,
)
from cell_explorer_api.services.value_facts import count_and_pair
from cell_explorer_api.services.value_map.store import apply_suggestions
from cell_explorer_api.services.value_map.view import mapped_fields, recorded_values

# Columns to count -> the IDs column an administrator set for the field each feeds, or None.
CountColumns = Callable[[StoreMetadata], Mapping[str, str | None]]

log = structlog.get_logger(__name__)

# Truncated so a verbose upstream traceback cannot bloat the row.
MAX_ERROR_LENGTH = 500


@dataclass(frozen=True)
class HarvestOutcome:
    status: str  # "ok" | "error"
    metadata: StoreMetadata | None = None
    error: str | None = None


async def _add_counts(
    zarr_store: ZarrStore, metadata: StoreMetadata, count_columns: CountColumns, ds: str
) -> StoreMetadata:
    """Fill counts and id pairs for the columns `count_columns` names; never raises."""
    try:
        wanted = dict(count_columns(metadata))
    except Exception as exc:
        log.warning("harvest.count_columns_failed", ds=ds, error=str(exc))
        return metadata
    facts = {column: dict(entry) for column, entry in metadata.value_facts.items()}
    for column, id_column in wanted.items():
        entry = facts.get(column)
        if entry is None:
            continue
        counts, pairs = await count_and_pair(zarr_store, column, id_column)
        if id_column is not None and pairs is None:
            # The IDs column is missing or unreadable in this version: keep the counts.
            counts, _ = await count_and_pair(zarr_store, column, None)
        entry.update(counts=counts, id_pairs=pairs, id_column=id_column if pairs is not None else None)
    return replace(metadata, value_facts=facts)


def _store_url(store: DatasetStore, datasource: Datasource) -> str:
    return f"{datasource.fetch_base_url}/{store.path}"


def _store_headers(dataset: Dataset, store: DatasetStore, datasource: Datasource) -> dict[str, str]:
    """Request headers for one store: none for a public dataset, else minted credentials."""
    if dataset.is_public:
        return {}
    return credential_to_headers(mint_credentials(datasource, store.path))


async def open_store_zarr(dataset: Dataset, store: DatasetStore, datasource: Datasource) -> ZarrStore:
    """Open one store's Zarr the way a harvest does. Raises on any failure."""
    return await ZarrStore.open(
        _store_url(store, datasource), headers=_store_headers(dataset, store, datasource))


async def pair_field_ids(
    metadata: DatasetStoreMetadata, zarr_store: ZarrStore | None, column: str, id_column: str | None,
) -> None:
    """Record `column`'s value -> ID pairs read from `id_column` on `metadata.value_facts`.

    With `id_column` None the pairs are dropped and the file is not read, so
    clearing always works. Raises ValueError when the IDs column cannot be read.
    """
    facts = {name: dict(entry) for name, entry in (metadata.value_facts or {}).items()}
    entry = facts.get(column)
    if entry is None:
        return  # values not recorded: a refresh pairs them
    if id_column is None:
        entry.update(id_pairs=None, id_column=None)
    else:
        counts, pairs = await count_and_pair(zarr_store, column, id_column)
        if pairs is None:
            raise ValueError(f"Could not read {id_column}")
        entry.update(counts=counts, id_pairs=pairs, id_column=id_column)
    metadata.value_facts = facts


async def harvest_store_metadata(
    dataset: Dataset,
    store: DatasetStore,
    datasource: Datasource,
    count_columns: CountColumns | None = None,
) -> HarvestOutcome:
    """Fetch metadata for one store of `dataset`. Never raises.

    `count_columns`, when given, names the columns to count (see CountColumns).

    `dataset` supplies access (is_public) and the log label; the URL and the
    credentials come from the store's path.
    """
    # fetch_base_url, not base_url: the API and the browser have different
    # network views of a datasource (docker-compose maps zarr-server to a host
    # port the API container cannot reach). The credential token is signed for
    # the store path, not the URL, so it works either way.
    url = _store_url(store, datasource)
    try:
        headers = _store_headers(dataset, store, datasource)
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
        if count_columns is not None:
            metadata = await _add_counts(zarr_store, metadata, count_columns, dataset.slug)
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
        row.value_facts = dict(md.value_facts)
        row.fetched_at = now
        row.error = None
    else:
        row.error = outcome.error

    db.add(row)
    return row


async def _auto_suggest(
    db: AsyncSession, dataset: Dataset, row: DatasetStoreMetadata,
    field_defs: Sequence[FieldDef], bindings: Mapping[str, tuple[str | None, str | None]],
) -> None:
    """Suggest targets for every resolving schema field that has no map entries yet.

    Flushes only. Each field runs in its own SAVEPOINT (all under one batch
    id), so a failure drops just that field's suggestions and the caller
    still commits the harvest. Never raises.
    """
    try:
        resolved = resolve_for_dataset(row, bindings, field_defs)
        facts = row.value_facts or {}
        batch_id = uuid.uuid4()
        started = (await db.exec(select(DatasetValueMap.field_key).where(
            DatasetValueMap.dataset_id == dataset.id).distinct())).all()
        listed = mapped_fields(resolved, field_defs)
        id_columns = await load_store_id_columns(db, row.store_id)
    except Exception as exc:
        log.warning("value_map.auto_suggest_failed", ds=dataset.slug, error=str(exc), exc_info=True)
        return
    for f in listed:
        recorded = recorded_values(resolved[f.key], facts, id_columns.get(f.key))
        if f.key in started or recorded is None:
            continue
        values, id_pairs = recorded
        try:
            async with db.begin_nested():
                await apply_suggestions(
                    db, dataset.id, f.key, values, id_pairs, actor="system", batch_id=batch_id)
        except Exception as exc:
            log.warning("value_map.auto_suggest_failed", ds=dataset.slug, field=f.key,
                        error=str(exc), exc_info=True)


async def harvest_and_store(
    db: AsyncSession,
    dataset: Dataset,
    store: DatasetStore,
    datasource: Datasource,
) -> DatasetStoreMetadata:
    """Harvest one store and persist the result. Does not commit."""
    started = time.monotonic()

    # Counts are only worth their reads for the columns feeding schema fields.
    field_defs = await load_fields(db)
    bindings = await load_store_bindings(db, store.id)
    id_columns = await load_store_id_columns(db, store.id)

    def count_columns(md: StoreMetadata) -> dict[str, str]:
        columns = [
            ColumnFacts(
                name, f.dtype, f.cardinality,
                tuple(f.values) if f.values is not None else None,
            )
            for name, f in md.obs_facets.items()
        ]
        resolved = resolve_bindings(columns, bindings, field_defs)
        schema = {f.key for f in field_defs if f.kind == "schema"}
        return {
            r.column: id_columns.get(key)
            for key, r in resolved.items()
            if key in schema and r.column is not None and r.problem is None
        }

    outcome = await harvest_store_metadata(dataset, store, datasource, count_columns)
    ms = round((time.monotonic() - started) * 1000)
    if outcome.status == "ok":
        log.info("harvest.ok", ds=dataset.slug, store=store.path, ms=ms)
    else:
        log.warning("harvest.failed", ds=dataset.slug, store=store.path, error=outcome.error)
    row = await store_harvest_result(db, store.id, outcome)
    # A candidate store's values are not the dataset's yet: suggest when it is activated.
    if outcome.status == "ok" and store.is_active:
        await _auto_suggest(db, dataset, row, field_defs, bindings)
    return row


async def suggest_on_activation(db: AsyncSession, dataset: Dataset, row: DatasetStoreMetadata) -> None:
    """Automatic suggestions from a store's harvest once it is the active store; failures are logged."""
    await _auto_suggest(db, dataset, row, await load_fields(db), await load_store_bindings(db, row.store_id))
