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
)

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
