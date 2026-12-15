"""Value facts: what a harvest records about obs column values, for value mapping.

For every categorical obs column with at most MAP_VALUE_CAP categories we keep
its category labels. Columns that feed a schema field also get per-label cell
counts and, when an ontology-id twin column exists, the ids each label is
paired with (one label may pair with several ids). `*_ontology_term_id`
columns carry values too, since pairs are built from them.

Counting reads the column's integer codes, never the labels, in blocks aligned
to the array's own chunks, so a 15M-cell column is a handful of chunk reads.
"""

from collections.abc import Iterator

import numpy as np
import structlog
from zarr_access import ZarrStore

log = structlog.get_logger(__name__)

# Codes read per request, rounded up to whole chunks.
_READ_TARGET = 4_000_000

ID_SUFFIX = "_ontology_term_id"


async def read_categories(zarr_store: ZarrStore, column: str) -> list[str]:
    """Read one column's category labels. Small: cardinality is already capped."""
    arr = await zarr_store.get_array(f"obs/{column}/categories")
    return [str(v) for v in await arr.getitem(slice(None))]


def sibling_id_column(
    column: str, obs_columns: set[str], canonical: str | None = None
) -> str | None:
    """The ontology-id twin of `column`: `<column>_ontology_term_id`, else the field's.

    `canonical` is the canonical name of the schema field the column feeds.
    """
    for base in (column, canonical):
        if base and f"{base}{ID_SUFFIX}" in obs_columns and f"{base}{ID_SUFFIX}" != column:
            return f"{base}{ID_SUFFIX}"
    return None


def _blocks(n: int, chunk: int, target: int = _READ_TARGET) -> Iterator[slice]:
    """Slices covering range(n), each a whole number of chunks (the last may be short)."""
    step = max(1, -(-target // chunk)) * chunk
    for start in range(0, n, step):
        yield slice(start, min(start + step, n))


async def _read_codes(zarr_store: ZarrStore, column: str) -> tuple[object, int]:
    arr = await zarr_store.get_array(f"obs/{column}/codes")
    chunk = (getattr(arr, "shards", None) or arr.chunks)[0]
    return arr, chunk


async def count_and_pair(
    zarr_store: ZarrStore, column: str, id_column: str | None
) -> tuple[dict[str, int] | None, dict[str, list[str]] | None]:
    """Per-label cell counts and label -> sorted ids, or (None, None) on any failure.

    Code -1 (missing) is skipped. Pairs are None when there is no id column.
    """
    try:
        labels = await read_categories(zarr_store, column)
        arr, chunk = await _read_codes(zarr_store, column)
        n = int(arr.shape[0])
        counts = np.zeros(len(labels), dtype=np.int64)
        id_arr = ids = None
        if id_column is not None:
            ids = await read_categories(zarr_store, id_column)
            id_arr, id_chunk = await _read_codes(zarr_store, id_column)
            if int(id_arr.shape[0]) != n:
                raise ValueError("id column length differs from column length")
            chunk = max(chunk, id_chunk)
        pair_keys: list[np.ndarray] = []
        for block in _blocks(n, chunk):
            codes = np.asarray(await arr.getitem(block)).astype(np.int64)
            valid = codes >= 0
            counts += np.bincount(codes[valid], minlength=len(labels))
            if id_arr is not None:
                id_codes = np.asarray(await id_arr.getitem(block)).astype(np.int64)
                both = valid & (id_codes >= 0)
                pair_keys.append(np.unique(codes[both] * len(ids) + id_codes[both]))
        pairs = None
        if ids is not None:
            merged = np.unique(np.concatenate(pair_keys)) if pair_keys else np.array([], dtype=np.int64)
            pairs = {}
            for key in merged.tolist():
                pairs.setdefault(labels[key // len(ids)], []).append(ids[key % len(ids)])
            pairs = {label: sorted(v) for label, v in pairs.items()}
        return dict(zip(labels, counts.tolist())), pairs
    except Exception as exc:
        log.warning("harvest.value_counts_failed", column=column, error=str(exc))
        return None, None


async def read_uns_facts(zarr_store: ZarrStore) -> dict[str, str | None]:
    """`uns` scalars the mapping needs; None for each that is absent or unreadable."""
    return {
        "schema_version": await _uns_scalar(zarr_store, "schema_version"),
        "organism_ontology_term_id": await _uns_scalar(zarr_store, "organism_ontology_term_id"),
    }


async def _uns_scalar(zarr_store: ZarrStore, key: str) -> str | None:
    value = None
    try:
        value = await (await zarr_store.get_array(f"uns/{key}")).getitem(())
    except Exception:
        try:
            value = dict((await zarr_store.get_group("uns")).attrs).get(key)
        except Exception:
            return None
    if isinstance(value, bytes):
        value = value.decode()
    value = str(value).strip() if value is not None else ""
    return value or None
