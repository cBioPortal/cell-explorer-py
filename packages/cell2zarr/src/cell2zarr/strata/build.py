"""Atomic strata table builder."""
from dataclasses import dataclass

import numpy as np
import scipy.sparse as sps
import zarr

from cell2zarr.strata.config import StrataConfig
from cell2zarr.strata.io import read_obs_categorical, read_x_block


@dataclass
class AtomicTable:
    """The four accumulators + their axis labels.

    sum_x  : (n_strata, n_genes) float32 — sum of expression
    sum_xx : (n_strata, n_genes) float32 — sum of squared expression
    nnz    : (n_strata, n_genes) int32   — count of non-zero cells
    n_cells: (n_strata,)         int32   — cell count per stratum
    """
    axis_names: list[str]
    stratum_keys: np.ndarray   # (n_strata, n_axes) string
    sum_x: np.ndarray          # (n_strata, n_genes) float32
    sum_xx: np.ndarray         # (n_strata, n_genes) float32
    nnz: np.ndarray            # (n_strata, n_genes) int32
    n_cells: np.ndarray        # (n_strata,) int32


MISSING_LABEL = "(missing)"


def _missing_label(categories: np.ndarray) -> str:
    """Label for missing values that no real category of the axis already uses."""
    taken = {str(c) for c in categories}
    label = MISSING_LABEL
    suffix = 2
    while label in taken:
        label = f"(missing {suffix})"
        suffix += 1
    return label


def compute_strata_mapping(
    root: zarr.Group,
    axis_names: list[str],
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Identify atomic strata from obs categoricals.

    Returns:
        stratum_keys: (n_strata, n_axes) string array — one row per populated stratum.
            Cells with a missing value on an axis are labelled MISSING_LABEL.
        cell_to_stratum: (n_obs,) int32 — each cell's stratum id
        n_cells: (n_strata,) int32 — cell count per stratum
    """
    columns = [read_obs_categorical(root, name) for name in axis_names]

    # Stack codes; one row per cell, one column per axis.
    code_matrix = np.column_stack([c.codes.astype(np.int64) for c in columns])

    # Find unique rows (i.e., unique stratum tuples). The inverse mapping gives
    # us each cell's stratum id.
    unique_codes, cell_to_stratum_64 = np.unique(
        code_matrix, axis=0, return_inverse=True
    )
    # Guard against numpy versions that return inverse with an extra dimension.
    cell_to_stratum = np.asarray(cell_to_stratum_64).ravel().astype(np.int32)
    n_strata = len(unique_codes)

    # Materialize stratum_keys as a (n_strata, n_axes) string array using each
    # axis's category list.
    # Missing values have code -1; numpy would read that as the last category,
    # so they get their own label instead.
    stratum_keys = np.empty((n_strata, len(axis_names)), dtype=object)
    for axis_idx, col in enumerate(columns):
        categories = np.asarray(col.categories, dtype=object)
        codes = unique_codes[:, axis_idx]
        present = codes >= 0
        stratum_keys[present, axis_idx] = categories[codes[present]]
        stratum_keys[~present, axis_idx] = _missing_label(categories)
    # Convert object dtype to fixed-width unicode sized to the longest value
    # so labels like "fallopian tube secretory epithelial cell" are preserved.
    max_len = max((len(str(s)) for s in stratum_keys.ravel()), default=1)
    stratum_keys = stratum_keys.astype(f"<U{max_len}")

    # Cell count per stratum.
    n_cells = np.bincount(cell_to_stratum, minlength=n_strata).astype(np.int32)

    return stratum_keys, cell_to_stratum, n_cells


GENE_BATCH = 30  # genes per accumulator iteration


def build_atomic(root: zarr.Group, config: StrataConfig) -> AtomicTable:
    """Build the atomic strata table by streaming X column-blocks.

    Algorithm:
      1. compute_strata_mapping() → stratum_keys, cell_to_stratum, n_cells
      2. Construct a sparse one-hot indicator (n_obs, n_atomic).
      3. For each gene batch:
           block_f32 = X[:, start:end].astype(float32)  ← upcast BEFORE math
           sum_x  += indicator.T @ block_f32
           sum_xx += indicator.T @ (block_f32 ** 2)
           nnz    += indicator.T @ (block_f32 > 0).astype(float32)
    """
    stratum_keys, cell_to_stratum, n_cells = compute_strata_mapping(
        root, config.atomic_axes
    )
    n_atomic = len(stratum_keys)
    n_genes = int(root["X"].shape[1])

    # Sparse one-hot: indicator[cell_i, stratum] = 1 iff cell_i is in that stratum.
    n_obs = cell_to_stratum.shape[0]
    indicator = sps.csr_matrix(
        (
            np.ones(n_obs, dtype=np.float32),
            (np.arange(n_obs), cell_to_stratum),
        ),
        shape=(n_obs, n_atomic),
    )
    indicator_T = indicator.T  # (n_atomic, n_obs), used in every batch

    sum_x = np.zeros((n_atomic, n_genes), dtype=np.float32)
    sum_xx = np.zeros((n_atomic, n_genes), dtype=np.float32)
    nnz = np.zeros((n_atomic, n_genes), dtype=np.int32)

    for start in range(0, n_genes, GENE_BATCH):
        end = min(start + GENE_BATCH, n_genes)
        block_f32 = read_x_block(root, slice(start, end))  # (n_obs, k), already float32

        # Each multiply is (n_atomic, n_obs) @ (n_obs, k) → (n_atomic, k)
        sum_x[:, start:end] = indicator_T @ block_f32
        sum_xx[:, start:end] = indicator_T @ (block_f32 * block_f32)
        nnz_block = indicator_T @ (block_f32 > 0).astype(np.float32)
        nnz[:, start:end] = nnz_block.astype(np.int32)

    return AtomicTable(
        axis_names=list(config.atomic_axes),
        stratum_keys=stratum_keys,
        sum_x=sum_x,
        sum_xx=sum_xx,
        nnz=nnz,
        n_cells=n_cells,
    )


from pathlib import Path  # noqa: E402

from cell2zarr.strata.derive import derive_coarse  # noqa: E402
from cell2zarr.strata.io import (  # noqa: E402
    consolidate_strata_metadata,
    has_strata,
    open_dataset,
    read_atomic,
    write_atomic,
    write_coarse,
)
from cell2zarr.strata.exceptions import (  # noqa: E402
    StrataConfigError,
    StrataExistsError,
)
from cell2zarr.strata.validate import (  # noqa: E402
    validate_obs_columns,
    estimate_atomic_cardinality,
)


def _coarse_slug(axes: list[str]) -> str:
    return "_".join(axes)


def build_strata(dataset_path: Path, config: StrataConfig) -> None:
    """End-to-end: validate, build atomic, derive coarse tables, write back to zarr.

    Modes:
      - normal: validate → build atomic → write atomic → derive+write coarse → consolidate
      - --force: same, but overwrites existing strata
      - --add-coarse-only: load existing atomic → derive+write new coarse → consolidate
        (no X read; no atomic rewrite)

    Raises StrataExistsError if atomic exists and neither --force nor
    --add-coarse-only is set, OR if --add-coarse-only is set but no atomic
    exists. Raises StrataConfigError if --add-coarse-only requests a coarse
    axis that the existing atomic doesn't carry.
    """
    root = open_dataset(dataset_path)

    if config.add_coarse_only:
        if not has_strata(root):
            raise StrataExistsError(
                f"--add-coarse-only requires an existing uns/strata/atomic/ in "
                f"{dataset_path}; found no atomic. Run a full build first."
            )
        atomic = read_atomic(root)
        unknown = [
            ax for axes in config.coarse for ax in axes
            if ax not in atomic.axis_names
        ]
        if unknown:
            raise StrataConfigError(
                f"--add-coarse-only: coarse axes {sorted(set(unknown))} are not "
                f"in the existing atomic's axes {atomic.axis_names}. "
                f"Full rebuild required to widen atomic."
            )
        for coarse_axes in config.coarse:
            coarse = derive_coarse(atomic, list(coarse_axes))
            write_coarse(root, _coarse_slug(coarse_axes), coarse, force=True)
        consolidate_strata_metadata(root)
        return

    # Pre-build gate: detect already-built strata BEFORE doing the work.
    if has_strata(root) and not config.force:
        raise StrataExistsError(
            f"uns/strata/atomic already exists in {dataset_path}. "
            f"Pass --force to rebuild, or --add-coarse-only to add coarse tables "
            f"without re-reading X."
        )

    validate_obs_columns(root, config.atomic_axes)
    estimate_atomic_cardinality(
        root, config.atomic_axes, max_cardinality=config.max_atomic_cardinality
    )

    atomic = build_atomic(root, config)
    write_atomic(root, atomic, force=config.force)

    for coarse_axes in config.coarse:
        coarse = derive_coarse(atomic, list(coarse_axes))
        write_coarse(root, _coarse_slug(coarse_axes), coarse, force=config.force)

    # Refresh consolidated metadata so production readers see the new groups.
    consolidate_strata_metadata(root)
