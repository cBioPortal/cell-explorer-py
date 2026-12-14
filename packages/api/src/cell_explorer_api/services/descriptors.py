"""Detect dataset descriptors (X value type, gene columns, gene reference) from a store.

Detection samples a bounded amount of data and never fails a harvest: each
descriptor is read separately, and a read error yields that descriptor's
"unknown"/None plus a `harvest.descriptor_failed` warning.
"""

import re
from collections.abc import Sequence

import numpy as np
import structlog
from zarr_access import AnnDataStore, ZarrStore

log = structlog.get_logger(__name__)

# Candidates in priority order, exact name match. The one list for the backend.
GENE_SYMBOL_COLUMNS: tuple[str, ...] = (
    "feature_name",
    "gene_symbol",
    "GeneSymbol",
    "gene_symbols",
    "var_name",
    "gene_name",
    "gene_short_name",
    "symbol",
    "name",
    "gene",
)
GENE_ID_COLUMNS: tuple[str, ...] = ("gene_ids", "gene_id", "ensembl_id")

DESCRIPTOR_NAMES: tuple[str, ...] = (
    "x_value_type",
    "gene_symbol_column",
    "gene_id_type",
    "gene_reference",
)
X_VALUE_TYPES = ("raw_counts", "log_normalized", "normalized", "scaled", "unknown")
GENE_ID_TYPES = ("ensembl", "symbol", "other", "unknown")

_ENSEMBL_RE = re.compile(r"^ENS[A-Z]*G\d{11}(\.\d+)?$")
# A symbol starts with a letter and is made of letters, digits and -._ ; a pure
# number or a coordinate string is "other".
_SYMBOL_RE = re.compile(r"^[A-Za-z][A-Za-z0-9._-]*$")
_LOG_MAX = 30.0
_SPARSE_SAMPLE = 100_000
_DENSE_COLUMNS = 8
_ID_SAMPLE = 2_000


def classify_values(values: np.ndarray) -> str:
    """Value type of a 1-D sample of X values. NaN is ignored."""
    v = np.asarray(values, dtype="float64").ravel()
    v = v[~np.isnan(v)]
    if v.size == 0 or not np.any(v != 0):
        return "unknown"
    if np.any(v < 0):
        return "scaled"
    if np.all(v == np.floor(v)):
        return "raw_counts"
    if v.max() <= _LOG_MAX:
        return "log_normalized"
    return "normalized"


def pick_gene_symbol_column(var_columns: Sequence[str]) -> str | None:
    """First candidate present in `var_columns`; None means the var index."""
    present = set(var_columns)
    return next((c for c in GENE_SYMBOL_COLUMNS if c in present), None)


def classify_gene_ids(ids: Sequence[str]) -> str:
    """ensembl when more than half match the Ensembl pattern, else symbol/other."""
    ids = [str(i) for i in ids]
    if not ids:
        return "unknown"
    if sum(bool(_ENSEMBL_RE.match(i)) for i in ids) * 2 > len(ids):
        return "ensembl"
    if sum(bool(_SYMBOL_RE.match(i)) for i in ids) * 2 > len(ids):
        return "symbol"
    return "other"


def _evenly_spaced(n: int, limit: int) -> np.ndarray:
    if n <= limit:
        return np.arange(n)
    return np.unique(np.linspace(0, n - 1, limit).astype(int))


async def _sample_x(zarr_store: ZarrStore, anndata: AnnDataStore) -> np.ndarray:
    """A bounded 1-D sample of X values (sparse data array or a few dense columns)."""
    if anndata.n_vars == 0 or anndata.n_obs == 0:
        return np.empty(0)
    try:
        x_group = await zarr_store.get_group("X")
        encoding = dict(x_group.attrs).get("encoding-type")
    except Exception:
        encoding = None
    if encoding in ("csr_matrix", "csc_matrix"):
        data = await zarr_store.get_array("X/data")
        n = min(int(data.shape[0]), _SPARSE_SAMPLE)
        return np.asarray(await data.getitem(slice(0, n)))
    arr = await zarr_store.get_array("X")
    rows = min(anndata.n_obs, int(arr.chunks[0]) if arr.chunks else anndata.n_obs)
    parts = [
        np.asarray(await arr.getitem((slice(0, rows), int(col)))).ravel()
        for col in _evenly_spaced(anndata.n_vars, _DENSE_COLUMNS)
    ]
    return np.concatenate(parts)


async def _read_strings(zarr_store: ZarrStore, path: str, limit: int) -> list[str]:
    """Up to `limit` evenly spaced values of a 1-D string array."""
    arr = await zarr_store.get_array(path)
    if not hasattr(arr, "shape"):
        # nullable-string-array: a group holding `values` (and a `mask`).
        arr = await zarr_store.get_array(f"{path}/values")
    n = int(arr.shape[0])
    if n <= limit:
        values = await arr.getitem(slice(None))
    else:
        values = await arr.get_orthogonal_selection((_evenly_spaced(n, limit),))
    return [v.decode() if isinstance(v, bytes) else str(v) for v in np.asarray(values)]


async def _var_index_name(zarr_store: ZarrStore) -> str:
    var = await zarr_store.get_group("var")
    return str(dict(var.attrs)["_index"])


async def _detect_gene_id_type(zarr_store: ZarrStore, anndata: AnnDataStore) -> str:
    if anndata.n_vars == 0:
        return "unknown"
    index_name = await _var_index_name(zarr_store)
    result = classify_gene_ids(await _read_strings(zarr_store, f"var/{index_name}", _ID_SAMPLE))
    if result == "ensembl":
        return result
    present = set(anndata.var_columns)
    for column in GENE_ID_COLUMNS:
        if column in present:
            if classify_gene_ids(await _read_strings(zarr_store, f"var/{column}", _ID_SAMPLE)) == "ensembl":
                return "ensembl"
            break
    return result


async def _detect_gene_reference(zarr_store: ZarrStore) -> str:
    version = None
    try:
        arr = await zarr_store.get_array("uns/schema_version")
        version = await arr.getitem(())
    except Exception:
        group = await zarr_store.get_group("uns")
        version = dict(group.attrs).get("schema_version")
    if isinstance(version, bytes):
        version = version.decode()
    version = str(version).strip() if version is not None else ""
    return f"cellxgene:{version}" if version else "unknown"


async def detect_descriptors(
    zarr_store: ZarrStore, anndata: AnnDataStore, *, source: str | None = None
) -> dict:
    """All four descriptors; a failed read yields that descriptor's unknown/None."""

    async def x_value_type() -> str:
        return classify_values(await _sample_x(zarr_store, anndata))

    async def gene_symbol_column() -> str | None:
        return pick_gene_symbol_column(anndata.var_columns)

    detectors = {
        "x_value_type": (x_value_type, "unknown"),
        "gene_symbol_column": (gene_symbol_column, None),
        "gene_id_type": (lambda: _detect_gene_id_type(zarr_store, anndata), "unknown"),
        "gene_reference": (lambda: _detect_gene_reference(zarr_store), "unknown"),
    }
    result: dict = {}
    for name, (detect, fallback) in detectors.items():
        try:
            result[name] = await detect()
        except Exception as exc:
            log.warning("harvest.descriptor_failed", store=source, descriptor=name, error=str(exc))
            result[name] = fallback
    return result
