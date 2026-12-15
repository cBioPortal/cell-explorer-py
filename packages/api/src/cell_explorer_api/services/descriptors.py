"""Detect dataset descriptors (X value type, gene columns, gene reference, resolved share) from a store.

Detection samples a bounded amount of data and never fails a harvest: each
descriptor is read separately, and a read error yields that descriptor's
"unknown"/None plus a `harvest.descriptor_failed` warning.
"""

import re
from collections.abc import Sequence
from typing import Literal

import numpy as np
import structlog
from pydantic import BaseModel
from zarr_access import AnnDataStore, ZarrStore

from cell_explorer_api.reference.files import read_gene_ids
from cell_explorer_api.reference.releases import reference_file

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
# Expressed in nearly every cell, so a sparse dense-X sample is rarely all zero.
_HOUSEKEEPING_GENES = ("ACTB", "GAPDH", "B2M", "MALAT1", "TMSB4X", "RPLP0")
_DENSE_ROWS = 100_000
_ID_SAMPLE = 2_000


def _value_stats(values: np.ndarray) -> tuple[bool, bool, bool, float]:
    """(any_nonzero, has_negative, all_integral, max) of a sample, NaN ignored."""
    v = np.asarray(values).ravel()
    v = v[~np.isnan(v)]
    if v.size == 0:
        return False, False, True, float("-inf")
    return (
        bool(np.any(v != 0)),
        bool(np.any(v < 0)),
        bool(np.all(v == np.floor(v))),
        float(v.max()),
    )


def _type_from_stats(stats: Sequence[tuple[bool, bool, bool, float]]) -> str:
    """The value-type rule over per-sample stats; same as one concatenated sample."""
    if not any(s[0] for s in stats):
        return "unknown"
    if any(s[1] for s in stats):
        return "scaled"
    if all(s[2] for s in stats):
        return "raw_counts"
    if max(s[3] for s in stats) <= _LOG_MAX:
        return "log_normalized"
    return "normalized"


def classify_values(values: np.ndarray) -> str:
    """Value type of a 1-D sample of X values. NaN is ignored."""
    return _type_from_stats([_value_stats(values)])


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


async def _sample_x(zarr_store: ZarrStore, anndata: AnnDataStore) -> list[np.ndarray]:
    """Bounded 1-D samples of X values: the sparse data array, or a few dense columns."""
    if anndata.n_vars == 0 or anndata.n_obs == 0:
        return []
    try:
        x_group = await zarr_store.get_group("X")
        encoding = dict(x_group.attrs).get("encoding-type")
    except Exception:
        encoding = None
    if encoding in ("csr_matrix", "csc_matrix"):
        data = await zarr_store.get_array("X/data")
        n = min(int(data.shape[0]), _SPARSE_SAMPLE)
        return [np.asarray(await data.getitem(slice(0, n)))]
    arr = await zarr_store.get_array("X")
    rows = min(anndata.n_obs, int(arr.chunks[0]) if arr.chunks else anndata.n_obs, _DENSE_ROWS)
    columns = await _dense_sample_columns(zarr_store, anndata)
    return [
        np.asarray(await arr.getitem((slice(0, rows), col))).ravel() for col in columns
    ]


async def _dense_sample_columns(zarr_store: ZarrStore, anndata: AnnDataStore) -> list[int]:
    """Housekeeping genes first, then evenly spaced columns, up to _DENSE_COLUMNS."""
    columns: list[int] = []
    try:
        symbol_column = pick_gene_symbol_column(anndata.var_columns)
        if symbol_column:
            names = await _read_var_column(anndata, symbol_column, anndata.n_vars)
        else:
            index = await _var_index_name(zarr_store)
            names = await _read_strings(zarr_store, f"var/{index}", anndata.n_vars)
        position = {}
        for i, name in enumerate(names):
            position.setdefault(name.upper(), i)
        columns = [position[g] for g in _HOUSEKEEPING_GENES if g in position]
    except Exception as exc:
        log.info("harvest.housekeeping_lookup_failed", error=str(exc))
    for col in _evenly_spaced(anndata.n_vars, _DENSE_COLUMNS):
        if len(columns) >= _DENSE_COLUMNS:
            break
        if int(col) not in columns:
            columns.append(int(col))
    return columns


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


async def _read_var_column(anndata: AnnDataStore, column: str, limit: int) -> list[str]:
    """Up to `limit` evenly spaced values of a var column (any encoding)."""
    values = np.asarray(await anndata.var_column(column), dtype=object)
    values = values[_evenly_spaced(len(values), limit)]
    return [v.decode() if isinstance(v, bytes) else str(v) for v in values]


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
            if classify_gene_ids(await _read_var_column(anndata, column, _ID_SAMPLE)) == "ensembl":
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


class ResolvedShare(BaseModel):
    share: float
    organism: Literal["human", "mouse"]
    release: str


def resolved_share(ids: Sequence[str]) -> dict | None:
    """Share of all `ids` found in the pinned GENCODE release of their organism.

    None when no id looks like an Ensembl gene id. Ids that do not resolve
    (spike-ins, symbols, retired genes) count against the share.
    """
    if not ids:
        return None
    stripped = [i.split(".", 1)[0] for i in ids]
    matching = [i for i in ids if _ENSEMBL_RE.match(i)]
    if not matching:
        return None
    human = sum(i.startswith("ENSG") for i in matching)
    mouse = sum(i.startswith("ENSMUSG") for i in matching)
    if human * 2 > len(matching):
        organism = "human"
    elif mouse * 2 > len(matching):
        organism = "mouse"
    else:
        return None
    known = read_gene_ids(organism)
    ref = reference_file("genes", "GENCODE", organism)
    return {
        "share": round(sum(i in known for i in stripped) / len(ids), 4),
        "organism": organism,
        "release": f"{ref.name} {ref.version}",
    }


async def _detect_resolved_share(zarr_store: ZarrStore, anndata: AnnDataStore) -> dict | None:
    """Share of the Ensembl-id column's ids found in GENCODE; every id is read."""
    if anndata.n_vars == 0:
        return None
    index_name = await _var_index_name(zarr_store)
    ids = await _read_strings(zarr_store, f"var/{index_name}", anndata.n_vars)
    if classify_gene_ids(ids) != "ensembl":
        present = set(anndata.var_columns)
        column = next((c for c in GENE_ID_COLUMNS if c in present), None)
        if column is None:
            return None
        ids = await _read_var_column(anndata, column, anndata.n_vars)
        if classify_gene_ids(ids) != "ensembl":
            return None
    return resolved_share(ids)


async def detect_descriptors(
    zarr_store: ZarrStore,
    anndata: AnnDataStore,
    *,
    source: str | None = None,
    ds: str | None = None,
) -> dict:
    """All five descriptors; a failed read yields that descriptor's unknown/None."""

    async def x_value_type() -> str:
        samples = await _sample_x(zarr_store, anndata)
        return _type_from_stats([_value_stats(sample) for sample in samples])

    async def gene_symbol_column() -> str | None:
        return pick_gene_symbol_column(anndata.var_columns)

    detectors = {
        "x_value_type": (x_value_type, "unknown"),
        "gene_symbol_column": (gene_symbol_column, None),
        "gene_id_type": (lambda: _detect_gene_id_type(zarr_store, anndata), "unknown"),
        "gene_reference": (lambda: _detect_gene_reference(zarr_store), "unknown"),
        "ensembl_resolved_share": (lambda: _detect_resolved_share(zarr_store, anndata), None),
    }
    result: dict = {}
    for name, (detect, fallback) in detectors.items():
        try:
            result[name] = await detect()
        except Exception as exc:
            log.warning(
                "harvest.descriptor_failed", ds=ds, store=source, descriptor=name, error=str(exc)
            )
            result[name] = fallback
    return result


_DEFAULTS: dict = {
    "x_value_type": "unknown",
    "gene_symbol_column": None,
    "gene_id_type": "unknown",
    "gene_reference": "unknown",
}


class Descriptors(BaseModel):
    x_value_type: str
    gene_symbol_column: str | None
    gene_id_type: str
    gene_reference: str
    ensembl_resolved_share: ResolvedShare | None = None


def effective_descriptors(detected: dict | None, overrides: dict) -> dict:
    """All five descriptors: override if its key is present, else detected, else default.

    An override of None for gene_symbol_column is a value (the var index), not
    "no override". ensembl_resolved_share is a measurement and is never overridden.
    """
    detected = detected or {}
    return {
        **{
            name: overrides[name] if name in overrides else detected.get(name, _DEFAULTS[name])
            for name in DESCRIPTOR_NAMES
        },
        "ensembl_resolved_share": detected.get("ensembl_resolved_share"),
    }


def validate_override(name: str, value: object, var_columns: Sequence[str] | None) -> object:
    """The value to store for an override, or ValueError with a user-facing message."""
    if name == "gene_symbol_column":
        if value is None:
            return None
        if var_columns is None:
            raise ValueError("store has no harvested var columns — refresh metadata first")
        if not isinstance(value, str) or value not in var_columns:
            raise ValueError(f"var column '{value}' not in this store")
        return value
    if name in ("x_value_type", "gene_id_type"):
        domain = X_VALUE_TYPES if name == "x_value_type" else GENE_ID_TYPES
        if value == "unknown" or value not in domain:
            allowed = ", ".join(v for v in domain if v != "unknown")
            raise ValueError(f"{name} must be one of: {allowed}")
        return value
    if name == "gene_reference":
        if not isinstance(value, str) or not value.strip():
            raise ValueError("gene_reference must be a non-empty string")
        value = value.strip()
        if len(value) > 100:
            raise ValueError("gene_reference must be at most 100 characters")
        return value
    raise ValueError("Unknown descriptor")
