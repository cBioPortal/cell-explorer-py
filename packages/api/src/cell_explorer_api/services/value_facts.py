"""Value facts: what a harvest records about obs column values, for value mapping.

For every categorical obs column with at most MAP_VALUE_CAP categories we keep
its category labels. Columns that feed a schema field also get per-label cell
counts and, when an ontology-id twin column exists, the ids each label is
paired with (one label may pair with several ids). `*_ontology_term_id`
columns carry values too, since pairs are built from them.

Counting reads the column's integer codes, never the labels, in blocks of at
most _READ_TARGET codes aligned to the array's shards (or chunks), so a 15M-cell
column is a handful of reads and memory stays bounded. The numpy work per block
runs in a thread.
"""

import asyncio
from collections.abc import Iterator

import numpy as np
import structlog
from zarr_access import ZarrStore

log = structlog.get_logger(__name__)

# Most codes read per request.
_READ_TARGET = 4_000_000

ID_SUFFIX = "_ontology_term_id"


async def read_categories(zarr_store: ZarrStore, column: str) -> list[str]:
    """Read one column's category labels. Small: cardinality is already capped."""
    arr = await zarr_store.get_array(f"obs/{column}/categories")
    return [str(v) for v in await arr.getitem(slice(None))]


# `is_primary` has no ontology; CELLxGENE's own flag column plays the id twin.
PRIMARY_COLUMN = "is_primary_data"
_BOOL_LABELS = ["False", "True"]


def sibling_id_column(
    column: str, obs_columns: set[str], canonical: str | None = None
) -> str | None:
    """The ontology-id twin of `column`: `<column>_ontology_term_id`, else the field's.

    `canonical` is the canonical name of the schema field the column feeds;
    for `is_primary` (canonical `is_primary_data`) the twin is that column.
    """
    for base in (column, canonical):
        if base and f"{base}{ID_SUFFIX}" in obs_columns and f"{base}{ID_SUFFIX}" != column:
            return f"{base}{ID_SUFFIX}"
    if canonical == PRIMARY_COLUMN and column != PRIMARY_COLUMN and PRIMARY_COLUMN in obs_columns:
        return PRIMARY_COLUMN
    return None


def _read_step(chunk: int, shard: int | None, target: int) -> int:
    """Codes per read: whole shards, else whole chunks, up to `target`; never over it."""
    for unit in (shard, chunk):
        if unit and unit <= target:
            return target // unit * unit
    return target


def _blocks(n: int, step: int) -> Iterator[slice]:
    """Slices of `step` covering range(n); the last may be short."""
    for start in range(0, n, step):
        yield slice(start, min(start + step, n))


async def _read_codes(zarr_store: ZarrStore, path: str) -> tuple[object, int]:
    """The codes array at `path` and its read step under the current _READ_TARGET."""
    arr = await zarr_store.get_array(path)
    shards = getattr(arr, "shards", None)
    return arr, _read_step(arr.chunks[0], shards[0] if shards else None, _READ_TARGET)


def _tally(
    codes: np.ndarray, id_codes: np.ndarray | None, n_labels: int, n_ids: int,
) -> tuple[np.ndarray, np.ndarray | None]:
    """One block's per-label counts and its unique (label, id) pair keys. CPU-bound."""
    valid = codes >= 0
    counts = np.bincount(codes[valid], minlength=n_labels)  # native dtype: no int64 copy
    if id_codes is None:
        return counts, None
    both = valid & (id_codes >= 0)
    return counts, np.unique(codes[both].astype(np.int64) * n_ids + id_codes[both])


async def count_and_pair(
    zarr_store: ZarrStore, column: str, id_column: str | None, *, id_is_bool: bool = False,
) -> tuple[dict[str, int] | None, dict[str, list[str]] | None]:
    """Per-label cell counts and label -> sorted ids, or (None, None) on any failure.

    Code -1 (missing) is skipped. Pairs are None when there is no id column.
    A bool id column (`id_is_bool`) pairs as "False"/"True".
    """
    try:
        labels = await read_categories(zarr_store, column)
        arr, step = await _read_codes(zarr_store, f"obs/{column}/codes")
        n = int(arr.shape[0])
        counts = np.zeros(len(labels), dtype=np.int64)
        id_arr = ids = None
        if id_column is not None:
            if id_is_bool:
                ids = _BOOL_LABELS
                id_arr, id_step = await _read_codes(zarr_store, f"obs/{id_column}")
            else:
                ids = await read_categories(zarr_store, id_column)
                id_arr, id_step = await _read_codes(zarr_store, f"obs/{id_column}/codes")
            if int(id_arr.shape[0]) != n:
                raise ValueError("id column length differs from column length")
            step = min(step, id_step)
        pair_keys: list[np.ndarray] = []
        for block in _blocks(n, step):
            codes = np.asarray(await arr.getitem(block))
            id_codes = np.asarray(await id_arr.getitem(block)) if id_arr is not None else None
            block_counts, keys = await asyncio.to_thread(
                _tally, codes, id_codes, len(labels), len(ids or ()))
            counts += block_counts
            if keys is not None:
                pair_keys.append(keys)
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
