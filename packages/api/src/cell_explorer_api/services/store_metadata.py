"""Extract catalog-facing facts from an open zarr store.

AnnDataStore.open() already derives n_obs, n_vars, obsm_keys, obs_columns and
var_columns from attrs alone — when consolidated metadata is present those reads
are served from the cached document, so this costs no extra round trip. Wrapping
it (rather than re-parsing the consolidated dict) guarantees the catalog's
numbers match what chat reports for the same dataset.

Deliberately strict: AnnDataStore.open() raises for a non-AnnData store or an
absent X, and this does not soften that. Catalog datasets are cell2zarr output
or curated, so they have a proper encoding-type and an X. Callers convert the
exception into a recorded harvest error.
"""

from dataclasses import dataclass, field
from typing import Literal

import structlog
from zarr_access import AnnDataStore, StrataStore, ZarrStore

from cell_explorer_api.services.descriptors import detect_descriptors
from cell_explorer_api.services import fields
from cell_explorer_api.services import value_facts as vf
from cell_explorer_api.services.value_facts import ID_SUFFIX, read_categories

log = structlog.get_logger(__name__)

@dataclass(frozen=True)
class ObsFacet:
    """One obs column's facet-relevant facts, keyed by its real column name."""

    dtype: str                # "categorical" | "numeric" | "string"
    cardinality: int | None   # None unless categorical with a readable size
    values: list[str] | None  # None unless categorical and under the cap


@dataclass(frozen=True)
class StoreMetadata:
    """Facts about a zarr store, all readable without touching cell data."""

    n_obs: int
    n_vars: int
    zarr_version: Literal[2, 3]
    obsm_keys: list[str]
    obs_columns: list[str]
    var_columns: list[str]
    layers: list[str]
    x_dtype: str | None
    x_encoding: str | None  # "array" | "csr_matrix" | "csc_matrix"
    obs_facets: dict[str, "ObsFacet"]
    # None = unknown (the strata read raised); the empty summary
    # {"schema_version": None, "atomic": None, "coarse": []} = no strata.
    strata: dict | None = None
    # obsm key -> column count (1-D arrays count as 1); a key whose shape
    # could not be read is absent.
    obsm_ncols: dict[str, int] = field(default_factory=dict)
    # x_value_type, gene_symbol_column, gene_id_type, gene_reference.
    descriptors: dict = field(default_factory=dict)
    # column -> {"values", "counts", "id_pairs", "id_column"}; see value_facts.
    value_facts: dict = field(default_factory=dict)
    # schema_version, organism_ontology_term_id from uns scalars.
    uns_facts: dict = field(default_factory=dict)


async def _layer_keys(zarr_store: ZarrStore) -> list[str]:
    """Array names under `layers`, or [] when the group is absent."""
    try:
        group = await zarr_store.get_group("layers")
    except Exception:
        return []
    return [key async for key in group.array_keys()]


async def _x_encoding_and_dtype(zarr_store: ZarrStore) -> tuple[str | None, str | None]:
    """Describe X without reading any of it.

    Mirrors AnnDataStore.open's group-then-array probe: sparse X is a group
    carrying `encoding-type`, dense X is a plain array.
    """
    try:
        x_group = await zarr_store.get_group("X")
        encoding = dict(x_group.attrs).get("encoding-type")
        # get_group() does not itself verify node type — it happily returns a
        # dense X array to us and reads its attrs. Only treat this as the
        # sparse case when encoding-type actually says so, otherwise fall
        # through to the dense-array probe below, mirroring AnnDataStore.open.
        if encoding not in ("csr_matrix", "csc_matrix"):
            raise ValueError(f"X is not a sparse group (encoding-type={encoding!r})")
        try:
            data = await zarr_store.get_array("X/data")
            return encoding, str(data.dtype)
        except Exception:
            return encoding, None
    except Exception:
        pass

    try:
        x_arr = await zarr_store.get_array("X")
        return "array", str(x_arr.dtype)
    except Exception:
        return None, None


def _categories_key(zarr_version: int, column: str) -> str:
    """Consolidated-metadata key for a column's categories node."""
    base = f"obs/{column}/categories"
    return base if zarr_version == 3 else f"{base}/.zarray"


def _column_dtype_key(zarr_version: int, column: str) -> str:
    """Consolidated-metadata key holding a non-categorical column's dtype.

    v3 carries `data_type` on the array node itself. v2 carries `dtype` on
    `.zarray` — `.zattrs` holds only `encoding-type`/`encoding-version`, never
    the dtype, so it must not be used here.
    """
    return f"obs/{column}" if zarr_version == 3 else f"obs/{column}/.zarray"


def _node_shape(node: dict | None) -> list | None:
    """`shape` sits at the node's top level in both v2 and v3 documents."""
    if not isinstance(node, dict):
        return None
    shape = node.get("shape")
    if shape is None:
        attrs = node.get("attributes")
        shape = attrs.get("shape") if isinstance(attrs, dict) else None
    return shape if isinstance(shape, list) else None


async def obsm_ncols(zarr_store: ZarrStore, obsm_keys: list[str]) -> dict[str, int]:
    """Column count of each obsm array; a 1-D array counts as 1.

    Read from consolidated metadata when present, else from the array itself.
    A key whose shape cannot be read is left out: its size is unknown.
    """
    cm = zarr_store.consolidated_metadata or {}
    suffix = "" if zarr_store.zarr_version == 3 else "/.zarray"
    ncols: dict[str, int] = {}
    for key in obsm_keys:
        shape = _node_shape(cm.get(f"obsm/{key}{suffix}"))
        if shape is None:
            try:
                shape = getattr(await zarr_store.get_array(f"obsm/{key}"), "shape", None)
            except Exception:
                shape = None
        if shape is None or len(shape) == 0:
            continue
        ncols[key] = int(shape[1]) if len(shape) >= 2 else 1
    return ncols


def obs_column_raw_dtype(zarr_store: ZarrStore, column: str) -> str:
    """A non-categorical column's stored dtype, e.g. "float32" or "|b1"; "" if unknown."""
    cm = zarr_store.consolidated_metadata or {}
    node = cm.get(_column_dtype_key(zarr_store.zarr_version, column)) or {}
    return str(node.get("data_type") or node.get("dtype") or "")


def discover_obs_facets(zarr_store: ZarrStore, obs_columns: list[str]) -> dict[str, ObsFacet]:
    """Facet facts for every obs column, from metadata alone — no requests.

    Cardinality comes from the categories node's shape, so the cap can be
    applied before any read: a 927,205-category column costs nothing to skip.
    """
    cm = zarr_store.consolidated_metadata
    if not cm:
        # No consolidated metadata document means we have not looked at any
        # column, not that every column is a plain string. Recording
        # ObsFacet("string", None, None) here would be a fabricated fact
        # (we know its dtype) rather than an absent one (we don't). An empty
        # dict correctly says "unknown", matching the spec's error table.
        return {}
    version = zarr_store.zarr_version
    facets: dict[str, ObsFacet] = {}

    for column in obs_columns:
        cat_node = cm.get(_categories_key(version, column))
        if cat_node is not None:
            shape = _node_shape(cat_node)
            # An unreadable shape means unknown size, which is treated as over
            # the cap — an unknown is exactly what the cap guards against.
            cardinality = int(shape[0]) if shape else None
            facets[column] = ObsFacet("categorical", cardinality, None)
            continue

        raw = obs_column_raw_dtype(zarr_store, column)
        numeric = raw.lstrip("|<>").startswith(("i", "u", "f", "b"))
        facets[column] = ObsFacet("numeric" if numeric else "string", None, None)

    return facets


def _eligible_for_values(column: str, facet: ObsFacet) -> bool:
    # The facet cap, not the binding cap: obs_facets values ship in the catalogue.
    return (
        facet.dtype == "categorical"
        and facet.cardinality is not None
        and facet.cardinality <= fields.FACET_VALUE_CAP
        and not column.endswith(ID_SUFFIX)
    )


async def _harvest_obs_facets(
    zarr_store: ZarrStore, obs_columns: list[str]
) -> dict[str, ObsFacet]:
    facets = discover_obs_facets(zarr_store, obs_columns)
    for column, facet in list(facets.items()):
        if not _eligible_for_values(column, facet):
            continue
        try:
            values = await read_categories(zarr_store, column)
        except Exception:
            # One unreadable column costs that column, not the dataset.
            continue
        facets[column] = ObsFacet(facet.dtype, facet.cardinality, values)
    return facets


async def _harvest_value_facts(
    zarr_store: ZarrStore, obs_columns: list[str], facets: dict[str, ObsFacet]
) -> dict[str, dict]:
    """Values for every categorical column up to MAP_VALUE_CAP; counts and pairs come later."""
    present = set(obs_columns)
    out: dict[str, dict] = {}
    for column, facet in facets.items():
        if (
            facet.dtype != "categorical"
            or facet.cardinality is None
            or facet.cardinality > fields.MAP_VALUE_CAP
        ):
            continue
        try:
            values = await vf.read_categories(zarr_store, column)
        except Exception:
            continue
        id_column = vf.sibling_id_column(column, present)
        out[column] = {
            "values": values, "counts": None, "id_pairs": None, "id_column": id_column,
        }
    for entry in out.values():
        if entry["id_column"] not in out:
            entry["id_column"] = None
    return out


async def _strata_summary(zarr_store: ZarrStore, source: str | None = None) -> dict | None:
    """Summarise uns/strata from group attrs, or None when it cannot be read.

    A failure here costs only the strata summary, never the harvest.
    """
    try:
        strata = await StrataStore.open(zarr_store)
        atomic = None
        axes = strata.atomic_axes()
        count = strata.atomic_strata_count()
        if axes is not None and count is not None:
            atomic = {"axes": axes, "n_strata": count}
        coarse = []
        for slug in strata.coarse_slugs():
            try:
                coarse.append(
                    {
                        "slug": slug,
                        "axes": strata.coarse_axes(slug),
                        "n_strata": strata.coarse_strata_count(slug),
                    }
                )
            except KeyError:
                # n_strata attr missing: leave the table out.
                continue
        return {"schema_version": strata.schema_version(), "atomic": atomic, "coarse": coarse}
    except Exception as exc:
        log.warning(
            "store_metadata.strata_summary_failed",
            source=source or "unknown store",
            error=str(exc),
        )
        return None


async def extract_store_metadata(
    zarr_store: ZarrStore, source: str | None = None, *, ds: str | None = None
) -> StoreMetadata:
    """Read catalog-facing metadata from an open store.

    Raises whatever AnnDataStore.open raises for a store that is not a
    readable AnnData store. ``source`` (the store URL) and ``ds`` (the dataset
    slug) only label log lines.
    """
    anndata = await AnnDataStore.open(zarr_store)
    x_encoding, x_dtype = await _x_encoding_and_dtype(zarr_store)
    obs_columns = list(anndata.obs_columns)
    obs_facets = await _harvest_obs_facets(zarr_store, obs_columns)
    obsm_keys = list(anndata.obsm_keys)
    value_facts = await _harvest_value_facts(zarr_store, obs_columns, obs_facets)

    return StoreMetadata(
        n_obs=anndata.n_obs,
        n_vars=anndata.n_vars,
        zarr_version=zarr_store.zarr_version,
        obsm_keys=obsm_keys,
        obs_columns=obs_columns,
        var_columns=list(anndata.var_columns),
        layers=await _layer_keys(zarr_store),
        x_dtype=x_dtype,
        x_encoding=x_encoding,
        obs_facets=obs_facets,
        strata=await _strata_summary(zarr_store, source),
        obsm_ncols=await obsm_ncols(zarr_store, obsm_keys),
        descriptors=await detect_descriptors(zarr_store, anndata, source=source, ds=ds),
        value_facts=value_facts,
        uns_facts=await vf.read_uns_facts(zarr_store),
    )
