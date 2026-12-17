"""Checks run on a dataset store before it can become the active one."""

import logging
from collections.abc import Mapping, Sequence

from fastapi import HTTPException
from zarr_access import AnnDataStore, ZarrStore

from cell_explorer_api.db.models import Dataset, DatasetStore, DatasetStoreMetadata, Datasource
from cell_explorer_api.services.credentials import credential_to_headers, mint_credentials
from cell_explorer_api.services.dataset_stores import store_fetch_url
from cell_explorer_api.services.descriptors import pick_gene_symbol_column
from cell_explorer_api.services.fields import FieldDef, metadata_columns, resolve_bindings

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

    for key, role in (("category", "colour"), ("categoryLabelsObsColumn", "label")):
        column = default_view.get(key)
        if column and column not in obs_columns:
            warnings.append(f"The default view's {role} column, '{column}', does not exist in this version.")

    category = default_view.get("category")
    highlighted = default_view.get("highlightedCategories")
    if category and highlighted and category in obs_columns:
        recorded = (facets.get(category) or {}).get("values")
        if recorded is not None:
            missing = [v for v in highlighted if v not in set(recorded)]
            if missing:
                warnings.append(
                    f"The default view highlights values that do not occur in column '{category}': "
                    f"{', '.join(map(str, missing))}."
                )

    gene = default_view.get("gene")
    if gene:
        if gene_names is None:
            warnings.append(
                "The default view's gene could not be checked: this version's gene list is unavailable."
            )
        elif gene not in gene_names:
            warnings.append(f"The default view's gene, '{gene}', does not exist in this version.")
    return warnings


# Missing obs columns listed by name before the rest are only counted.
MISSING_COLUMNS_SHOWN = 10


def _field_sources(
    meta: DatasetStoreMetadata,
    bindings: Mapping[str, tuple[str | None, str | None]],
    fields: Sequence[FieldDef],
) -> dict[str, tuple[str, str] | None]:
    """Field key -> ("column", name) or ("constant", value) in this store (None: neither)."""
    resolved = resolve_bindings(metadata_columns(meta), bindings, fields)
    out: dict[str, tuple[str, str] | None] = {}
    for key, r in resolved.items():
        if r.problem is None and r.column is not None:
            out[key] = ("column", r.column)
        elif r.constant is not None:
            out[key] = ("constant", r.constant)
        else:
            out[key] = None
    return out


def store_change_warnings(
    active: DatasetStoreMetadata | None,
    candidate: DatasetStoreMetadata | None,
    active_bindings: Mapping[str, tuple[str | None, str | None]],
    candidate_bindings: Mapping[str, tuple[str | None, str | None]],
    fields: Sequence[FieldDef],
) -> list[str]:
    """What would change if `candidate` replaced the `active` store.

    Each store is read with its own links. Every field, in fields order, whose
    column would be lost or switched (to another column or to a constant); then
    obs columns and obsm keys the candidate lacks. Additions are not reported.
    Empty unless both stores have been harvested successfully at least once.
    """
    if active is None or candidate is None:
        return []
    if active.fetched_at is None or candidate.fetched_at is None:
        return []
    warnings: list[str] = []

    before = _field_sources(active, active_bindings, fields)
    after = _field_sources(candidate, candidate_bindings, fields)
    for field in fields:
        old, new = before.get(field.key), after.get(field.key)
        if old is None or old == new:
            continue
        was = f"column '{old[1]}'" if old[0] == "column" else f"the constant '{old[1]}'"
        if new is None:
            warnings.append(f"The {field.label} field would have no column assigned; it reads from {was} in the live version.")
        else:
            now = f"column '{new[1]}'" if new[0] == "column" else f"the constant '{new[1]}'"
            warnings.append(f"The {field.label} field would read from {now} instead of {was}.")

    candidate_columns = set(candidate.obs_columns or [])
    missing = [c for c in active.obs_columns or [] if c not in candidate_columns]
    if missing:
        shown = ", ".join(missing[:MISSING_COLUMNS_SHOWN])
        more = len(missing) - MISSING_COLUMNS_SHOWN
        warnings.append(
            f"Cell metadata columns in the live version that this version lacks: {shown}"
            + (f", and {more} more." if more > 0 else ".")
        )

    candidate_obsm = set(candidate.obsm_keys or [])
    missing_obsm = [k for k in active.obsm_keys or [] if k not in candidate_obsm]
    if missing_obsm:
        warnings.append(
            f"Embeddings in the live version that this version lacks: {', '.join(missing_obsm)}."
        )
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
        column = pick_gene_symbol_column(list(var.columns))
        if column is not None:
            names.update(str(v) for v in var[column].values)
        return names
    except Exception as exc:
        logger.warning("could not load gene names for %s: %s", dataset.slug, exc)
        return None
