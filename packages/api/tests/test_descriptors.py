"""Tests for descriptor detection."""

import numpy as np
import pytest
from zarr_access import AnnDataStore, ZarrStore

from log_events import log_events
from cell_explorer_api.services import descriptors
from cell_explorer_api.services.descriptors import (
    classify_gene_ids,
    classify_values,
    detect_descriptors,
    pick_gene_symbol_column,
    resolved_share,
    validate_override,
)
from cell_explorer_api.reference.files import read_gene_ids

@pytest.mark.parametrize(
    "values, expected",
    [
        ([0, 1, 5, 12], "raw_counts"),
        ([0, 0.69, 2.3], "log_normalized"),
        ([0, 0.5, 250.7], "normalized"),
        ([-0.4, 1.2], "scaled"),
        ([0, 0, 0], "unknown"),
        ([], "unknown"),
        ([0, np.nan, 3], "raw_counts"),
    ],
)
def test_classify_values(values, expected):
    assert classify_values(np.array(values, dtype="float64")) == expected


def test_classify_values_float16_counts():
    assert classify_values(np.array([0, 2048], dtype="float16")) == "raw_counts"


def test_pick_gene_symbol_column():
    assert pick_gene_symbol_column(["gene_ids", "feature_name", "gene_symbol"]) == "feature_name"
    assert pick_gene_symbol_column(["gene_symbols"]) == "gene_symbols"
    assert pick_gene_symbol_column(["gene_ids"]) is None
    assert pick_gene_symbol_column(["Feature_Name"]) is None


def test_classify_gene_ids():
    assert classify_gene_ids(["ENSG00000141510", "ENSG00000146648.17", "CD3E"]) == "ensembl"
    assert classify_gene_ids(["CD3E", "MS4A1", "HLA-DRA", "MT-CO1"]) == "symbol"
    assert classify_gene_ids(["1", "2", "chr1:100-200"]) == "other"
    assert classify_gene_ids([]) == "unknown"


async def _open(base_url: str, name: str):
    store = await ZarrStore.open(f"{base_url}/{name}")
    return store, await AnnDataStore.open(store)


@pytest.mark.asyncio(loop_scope="session")
async def test_detect_dense_counts(zarr_server):
    store, ad_store = await _open(zarr_server, "counts_v3.zarr")
    assert await detect_descriptors(store, ad_store) == {
        "x_value_type": "raw_counts",
        "gene_symbol_column": "feature_name",
        "gene_id_type": "ensembl",
        "gene_reference": "cellxgene:5.2.0",
        "ensembl_resolved_share": {"share": 0.4, "organism": "human", "release": "GENCODE v44"},
    }


@pytest.mark.asyncio(loop_scope="session")
async def test_detect_sparse_counts(zarr_server):
    store, ad_store = await _open(zarr_server, "counts_csr_v3.zarr")
    result = await detect_descriptors(store, ad_store)
    assert result["x_value_type"] == "raw_counts"
    assert result["gene_reference"] == "cellxgene:5.2.0"


@pytest.mark.asyncio(loop_scope="session")
async def test_detect_without_schema_version(zarr_server):
    store, ad_store = await _open(zarr_server, "tiny_v3.zarr")
    assert (await detect_descriptors(store, ad_store))["gene_reference"] == "unknown"


@pytest.mark.asyncio(loop_scope="session")
async def test_detect_survives_unreadable_x(zarr_server, monkeypatch, caplog):
    store, ad_store = await _open(zarr_server, "counts_v3.zarr")

    async def boom(*_a, **_k):
        raise OSError("chunk unreadable")

    monkeypatch.setattr(descriptors, "_sample_x", boom)
    result = await detect_descriptors(store, ad_store, source="counts_v3")
    assert result["x_value_type"] == "unknown"
    assert result["gene_symbol_column"] == "feature_name"
    assert result["gene_id_type"] == "ensembl"
    (event,) = [e for e in log_events(caplog) if e["event"] == "harvest.descriptor_failed"]
    assert event["descriptor"] == "x_value_type"
    assert event["store"] == "counts_v3"
    assert "chunk unreadable" in event["error"]


@pytest.mark.asyncio(loop_scope="session")
async def test_detect_zero_genes(zarr_server, monkeypatch):
    store, ad_store = await _open(zarr_server, "counts_v3.zarr")
    monkeypatch.setattr(type(ad_store), "n_vars", property(lambda self: 0))
    result = await detect_descriptors(store, ad_store)
    assert result["x_value_type"] == "unknown"
    assert result["gene_id_type"] == "unknown"


class _FakeX:
    shape = (12_000_000, 50)
    chunks = (12_000_000, 1)

    default = np.ones(1)

    def __init__(self, columns):
        self.columns = columns
        self.reads = []

    async def getitem(self, sel):
        rows, col = sel
        self.reads.append((rows, col))
        return np.asarray(self.columns.get(col, self.default), dtype="float32")


class _FakeStore:
    def __init__(self, x):
        self.x = x

    async def get_group(self, path):
        raise KeyError(path)

    async def get_array(self, path):
        return self.x


class _FakeAnnData:
    n_obs, n_vars = 12_000_000, 50


@pytest.mark.asyncio
async def test_dense_sample_is_bounded():
    x = _FakeX({})
    await descriptors._sample_x(_FakeStore(x), _FakeAnnData())
    assert len(x.reads) == 8
    assert {r[0] for r in x.reads} == {slice(0, 100_000)}
    assert len({r[1] for r in x.reads}) == 8


@pytest.mark.asyncio
async def test_dense_columns_combined():
    x = _FakeX({0: [1, 2, 3]})
    cols = {int(c) for c in descriptors._evenly_spaced(50, 8)}
    x.columns = {c: [1, 2, 3] for c in cols}
    x.columns[min(cols)] = [-0.5, 1.5]
    result = await detect_descriptors(_FakeStore(x), _FakeAnnData())
    assert result["x_value_type"] == "scaled"


def test_combined_stats_match_concatenated_sample():
    parts = [np.array([0, 3.0]), np.array([0, 0.5]), np.array([0, 40.0])]
    stats = [descriptors._value_stats(p) for p in parts]
    assert descriptors._type_from_stats(stats) == classify_values(np.concatenate(parts)) == "normalized"
    assert descriptors._type_from_stats([descriptors._value_stats(np.zeros(3))] * 2) == "unknown"


class _NamedAnnData:
    n_obs, n_vars = 12_000_000, 50
    var_columns = ["feature_name"]

    def __init__(self, names):
        self.names = names

    async def var_column(self, _name):
        return np.array(self.names, dtype=object)


@pytest.mark.asyncio
async def test_housekeeping_gene_is_sampled_when_other_columns_are_zero():
    names = [f"G{i}" for i in range(50)]
    names[3] = "actb"
    x = _FakeX({3: [4, 9, 0]})
    x.default = np.zeros(2)  # every other column is all zero
    assert 3 not in descriptors._evenly_spaced(50, 8)
    result = await detect_descriptors(_FakeStore(x), _NamedAnnData(names))
    assert result["x_value_type"] == "raw_counts"
    assert 3 in {r[1] for r in x.reads}
    assert len(x.reads) <= 8


@pytest.mark.asyncio
async def test_name_lookup_failure_falls_back_to_evenly_spaced():
    x = _FakeX({})
    x.columns = {int(c): [1, 2] for c in descriptors._evenly_spaced(50, 8)}
    # _FakeStore has no var group, so the name read fails.
    result = await detect_descriptors(_FakeStore(x), _FakeAnnData())
    assert result["x_value_type"] == "raw_counts"


@pytest.mark.asyncio(loop_scope="session")
async def test_housekeeping_gene_found_in_categorical_symbol_column(zarr_server):
    store, ad_store = await _open(zarr_server, "categorical_symbols_v3.zarr")
    assert 3 not in descriptors._evenly_spaced(40, 8)
    assert (await detect_descriptors(store, ad_store))["x_value_type"] == "scaled"


def test_resolved_share_strips_versions():
    assert resolved_share(["ENSG00000000003.15", "ENSG00000000005"]) == {
        "share": 1.0,
        "organism": "human",
        "release": "GENCODE v44",
    }


def test_resolved_share_counts_unresolved_and_spike_ins():
    r = resolved_share(["ENSG00000000003", "ENSG00000000001", "ERCC-00002", "ENSG00000000005"])
    assert r["share"] == 0.5 and r["organism"] == "human"


def test_resolved_share_mouse():
    mouse_id = sorted(read_gene_ids("mouse"))[0]
    assert resolved_share([mouse_id])["release"] == "GENCODE vM33"


def test_resolved_share_none_without_ensembl_ids():
    assert resolved_share(["CD3E", "MS4A1"]) is None
    assert resolved_share([]) is None


@pytest.mark.asyncio(loop_scope="session")
async def test_resolved_share_failure_does_not_fail_harvest(zarr_server, monkeypatch, caplog):
    store, ad_store = await _open(zarr_server, "counts_v3.zarr")

    def boom(_ids):
        raise OSError("reference unreadable")

    monkeypatch.setattr(descriptors, "resolved_share", boom)
    result = await detect_descriptors(store, ad_store, source="counts_v3")
    assert result["ensembl_resolved_share"] is None
    assert result["gene_id_type"] == "ensembl"
    (event,) = [e for e in log_events(caplog) if e["event"] == "harvest.descriptor_failed"]
    assert event["descriptor"] == "ensembl_resolved_share"


def test_resolved_share_is_not_overridable():
    with pytest.raises(ValueError, match="Unknown descriptor"):
        validate_override("ensembl_resolved_share", 0.9, [])
