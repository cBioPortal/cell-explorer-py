"""Checks run on a dataset store before it can become the active one."""

import logging
from collections.abc import Mapping, Sequence

from fastapi import HTTPException
from zarr_access import AnnDataStore, ZarrStore

from cell_explorer_api.db.models import Dataset, DatasetStore, DatasetStoreMetadata, Datasource
from cell_explorer_api.services.credentials import credential_to_headers, mint_credentials
from cell_explorer_api.services.dataset_stores import store_fetch_url
from cell_explorer_api.services.facets import (
    ColumnFacts,
    FacetDefinition,
    column_facts,
    resolve_dataset_facets,
)
from cell_explorer_api.services.zarr_adapter import GENE_SYMBOL_COLUMNS

logger = logging.getLogger(__name__)


def explorable_problems(meta: DatasetStoreMetadata | None) -> list[str]:
    """Why a store cannot be explored; empty means it can. Reads metadata only."""
    if meta is None:
        return ["not harvested"]
    # A failed latest harvest blocks even if an earlier one succeeded.
    if meta.status != "ok":
        return ["last harvest failed"]
    if meta.fetched_at is None:
        return ["not harvested"]
    problems: list[str] = []
    if not meta.n_obs:
        problems.append("no cells")
    if not meta.n_vars:
        problems.append("no genes")
    if meta.x_encoding is None:
        problems.append("no expression matrix (X)")
    ncols = meta.obsm_ncols or {}
    if not any(n >= 2 for n in ncols.values()):
        # A key without a count was never measured (e.g. copied in by the
        # metadata-per-store migration), so its absence proves nothing.
        if any(key not in ncols for key in meta.obsm_keys or []):
            problems.append("embedding sizes unknown — refresh metadata")
        else:
            problems.append("no 2-D embedding in obsm")
    return problems


def not_explorable(problems: list[str]) -> HTTPException:
    """The 409 for a refused activation."""
    return HTTPException(
        status_code=409,
        detail={"message": "Store is not explorable", "problems": problems},
    )


def default_view_warnings(
    default_view: dict | None,
    meta: DatasetStoreMetadata | None,
    gene_names: set[str] | None,
) -> list[str]:
    """What in a dataset's default view would not resolve against this store."""
    if not default_view:
        return []
    warnings: list[str] = []
    obs_columns = set(meta.obs_columns or []) if meta is not None else set()
    facets = (meta.obs_facets or {}) if meta is not None else {}

    for key in ("category", "categoryLabelsObsColumn"):
        column = default_view.get(key)
        if column and column not in obs_columns:
            warnings.append(f"{key} column '{column}' not in store")

    category = default_view.get("category")
    highlighted = default_view.get("highlightedCategories")
    if category and highlighted and category in obs_columns:
        recorded = (facets.get(category) or {}).get("values")
        if recorded is not None:
            missing = [v for v in highlighted if v not in set(recorded)]
            if missing:
                warnings.append(
                    f"highlightedCategories not in column '{category}': {', '.join(map(str, missing))}"
                )

    gene = default_view.get("gene")
    if gene:
        if gene_names is None:
            warnings.append("could not check gene: store genes unavailable")
        elif gene not in gene_names:
            warnings.append(f"gene '{gene}' not in store")
    return warnings


# Missing obs columns listed by name before the rest are only counted.
MISSING_COLUMNS_SHOWN = 10


def _filter_columns(
    meta: DatasetStoreMetadata,
    facet_columns: Mapping[str, str | None] | None,
    definitions: Sequence[FacetDefinition],
) -> dict[str, str]:
    """Filter key -> the obs column it uses in this store."""
    facts = column_facts(meta.obs_facets) or [
        ColumnFacts(name, None, None) for name in meta.obs_columns or []
    ]
    tags = resolve_dataset_facets(facts, facet_columns, definitions)
    return {key: column for column, key in tags.items()}


def store_change_warnings(
    active: DatasetStoreMetadata | None,
    candidate: DatasetStoreMetadata | None,
    facet_columns: Mapping[str, str | None] | None,
    definitions: Sequence[FacetDefinition],
) -> list[str]:
    """What visitors would lose if `candidate` replaced the `active` store.

    Filters that resolve differently, obs columns and obsm keys the candidate
    lacks. Additions are not reported. Empty unless both stores have been
    harvested successfully at least once.
    """
    if active is None or candidate is None:
        return []
    if active.fetched_at is None or candidate.fetched_at is None:
        return []
    warnings: list[str] = []

    before = _filter_columns(active, facet_columns, definitions)
    after = _filter_columns(candidate, facet_columns, definitions)
    candidate_columns = set(candidate.obs_columns or [])
    for definition in definitions:
        old, new = before.get(definition.key), after.get(definition.key)
        if old == new:
            continue
        prefix = f"filter '{definition.key}':"
        if new is not None:
            warnings.append(f"{prefix} now uses column '{new}'")
        elif old not in candidate_columns:
            warnings.append(f"{prefix} column '{old}' not in store")
        else:
            warnings.append(f"{prefix} column '{old}' no longer usable as a filter")

    missing = [c for c in active.obs_columns or [] if c not in candidate_columns]
    if missing:
        shown = ", ".join(missing[:MISSING_COLUMNS_SHOWN])
        more = len(missing) - MISSING_COLUMNS_SHOWN
        warnings.append(
            f"obs columns not in store: {shown}" + (f" (+{more} more)" if more > 0 else "")
        )

    candidate_obsm = set(candidate.obsm_keys or [])
    missing_obsm = [k for k in active.obsm_keys or [] if k not in candidate_obsm]
    if missing_obsm:
        warnings.append(f"obsm keys not in store: {', '.join(missing_obsm)}")
    return warnings


async def load_gene_names(
    dataset: Dataset, store: DatasetStore, datasource: Datasource
) -> set[str] | None:
    """var_names plus the first gene-symbol column present; None on any failure."""
    try:
        headers: dict[str, str] = {}
        if not dataset.is_public:
            headers = credential_to_headers(mint_credentials(datasource, store.path))
        zarr_store = await ZarrStore.open(store_fetch_url(datasource, store), headers=headers)
        anndata = await AnnDataStore.open(zarr_store)
        var = await anndata.var()
        names = {str(v) for v in var.index}
        for column in GENE_SYMBOL_COLUMNS:
            if column in var.columns:
                names.update(str(v) for v in var[column].values)
                break
        return names
    except Exception as exc:
        logger.warning("could not load gene names for %s: %s", dataset.slug, exc)
        return None
