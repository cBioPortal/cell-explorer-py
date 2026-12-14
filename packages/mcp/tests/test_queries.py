import numpy as np
import pytest

from cell_explorer_mcp import queries
from cell_explorer_mcp.queries import QueryError


def _dense(adata):
    return np.asarray(adata.X, dtype="float64")


async def test_search_genes_ranks_exact_then_prefix(pbmc):
    result = await queries.search_genes(pbmc, "cd79", limit=10)
    assert {m["symbol"] for m in result["matches"]} == {"CD79A", "CD79B"}

    ranked = await queries.search_genes(pbmc, "cd7")
    symbols = [m["symbol"] for m in ranked["matches"]]
    assert symbols[0] == "CD72"
    assert set(symbols[1:3]) == {"CD79A", "CD79B"}

    exact = await queries.search_genes(pbmc, "nkg7")
    assert exact["matches"][0]["symbol"] == "NKG7"


async def test_search_genes_rejects_empty_query(pbmc):
    with pytest.raises(QueryError):
        await queries.search_genes(pbmc, "  ")


async def test_gene_expression_strata_matches_x(strata_tiny, strata_tiny_adata):
    X = _dense(strata_tiny_adata)
    cell_type = strata_tiny_adata.obs["cell_type"].to_numpy()

    result = await queries.gene_expression(strata_tiny, "gene3", group_by="cell_type")

    assert result["source"] == "strata"
    assert result["overall"]["n_cells"] == 50
    assert result["overall"]["mean"] == pytest.approx(X[:, 2].mean(), abs=1e-4)
    by_group = {g["group"]: g for g in result["groups"]}
    for group in ("A", "B", "C"):
        col = X[cell_type == group, 2]
        assert by_group[group]["n_cells"] == col.size
        assert by_group[group]["mean"] == pytest.approx(col.mean(), abs=1e-4)
        assert by_group[group]["fraction_expressing"] == pytest.approx((col > 0).mean(), abs=1e-4)
    means = [g["mean"] for g in result["groups"]]
    assert means == sorted(means, reverse=True)


async def test_gene_expression_cells_path_for_column_without_strata(strata_tiny, strata_tiny_adata):
    X = _dense(strata_tiny_adata)
    donor = strata_tiny_adata.obs["donor"].to_numpy()

    result = await queries.gene_expression(strata_tiny, "GENE4", group_by="donor")

    assert result["gene"] == "gene4"
    assert result["source"] == "cells"
    by_group = {g["group"]: g for g in result["groups"]}
    for group in ("d1", "d2"):
        col = X[donor == group, 3]
        assert by_group[group]["mean"] == pytest.approx(col.mean(), abs=1e-4)
        assert by_group[group]["fraction_expressing"] == pytest.approx((col > 0).mean(), abs=1e-4)


async def test_gene_expression_unknown_gene_suggests(pbmc):
    with pytest.raises(QueryError, match=r"Similar: CD79[AB], CD79[AB]"):
        await queries.gene_expression(pbmc, "CD79X")


async def test_gene_expression_rejects_non_categorical_group_by(pbmc):
    with pytest.raises(QueryError, match="not categorical"):
        await queries.gene_expression(pbmc, "CD79A", group_by="n_counts")


async def test_gene_column_read_is_capped(pbmc, monkeypatch):
    monkeypatch.setattr(queries, "MAX_X_COLUMN_CELLS", 100)
    with pytest.raises(QueryError, match="per-cell reads are limited"):
        await queries.gene_expression(pbmc, "CD79A", group_by="louvain")


async def test_top_genes_strata_matches_x(strata_tiny, strata_tiny_adata):
    X = _dense(strata_tiny_adata)
    mask = strata_tiny_adata.obs["cell_type"].to_numpy() == "B"
    expected = X[mask].mean(axis=0)

    result = await queries.top_genes(strata_tiny, "cell_type", "B", n=3)

    assert result["source"] == "strata"
    assert result["n_cells"] == int(mask.sum())
    got = [g["mean"] for g in result["genes"]]
    assert got == pytest.approx(sorted(expected, reverse=True)[:3], abs=1e-4)


async def test_top_genes_x_scan_without_strata(pbmc, pbmc_adata):
    X = _dense(pbmc_adata)
    mask = pbmc_adata.obs["louvain"].to_numpy() == "B cells"
    means = X[mask].mean(axis=0)
    expected = [str(pbmc_adata.var_names[i]) for i in np.argsort(-means, kind="stable")[:5]]

    result = await queries.top_genes(pbmc, "louvain", "B cells", n=5)

    assert result["source"] == "cells"
    assert [g["symbol"] for g in result["genes"]] == expected


async def test_top_genes_x_scan_is_capped(pbmc, monkeypatch):
    monkeypatch.setattr(queries, "MAX_X_SCAN_ELEMENTS", 1000)
    with pytest.raises(QueryError, match="exceeds this server's limit"):
        await queries.top_genes(pbmc, "louvain", "B cells")


async def test_top_genes_unknown_group(strata_tiny):
    with pytest.raises(QueryError, match="not in 'cell_type'"):
        await queries.top_genes(strata_tiny, "cell_type", "Z")


async def test_obs_column_values_categorical(pbmc, pbmc_adata):
    result = await queries.obs_column_values(pbmc, "louvain", limit=3)
    counts = pbmc_adata.obs["louvain"].value_counts()
    assert result["dtype"] == "categorical"
    assert result["n_values"] == len(counts)
    assert [v["count"] for v in result["values"]] == counts.iloc[:3].tolist()
    assert result["other_count"] == int(counts.iloc[3:].sum())


async def test_obs_column_values_numeric(pbmc, pbmc_adata):
    result = await queries.obs_column_values(pbmc, "n_genes")
    assert result["dtype"] == "numeric"
    assert result["stats"]["max"] == pbmc_adata.obs["n_genes"].max()


async def test_obs_column_values_unknown_column(pbmc):
    with pytest.raises(QueryError, match="Available: "):
        await queries.obs_column_values(pbmc, "nope")


def _entry(*obs_columns):
    return {"metadata": {"obs_columns": list(obs_columns)}}


def _forbid_reads(monkeypatch, ds):
    async def no_read(name):
        raise AssertionError(f"obs column {name!r} was read")

    monkeypatch.setattr(ds, "obs_column", no_read)


async def test_obs_column_values_refuses_per_cell_ids_before_reading(generated, monkeypatch):
    _forbid_reads(monkeypatch, generated)
    entry = _entry({"name": "cluster", "dtype": "categorical", "cardinality": 927_205})
    with pytest.raises(QueryError, match="927,205 distinct values"):
        await queries.obs_column_values(generated, "cluster", entry=entry)


async def test_obs_column_values_refuses_high_cardinality_without_metadata(generated, monkeypatch):
    monkeypatch.setattr(queries, "MAX_DISTINCT_VALUES", 59)
    with pytest.raises(QueryError, match="60 distinct values"):
        await queries.obs_column_values(generated, "cluster")
    assert "cluster" not in generated._obs_cache


async def test_obs_column_values_returns_up_to_500_values(generated):
    result = await queries.obs_column_values(generated, "cluster", limit=500)
    assert len(result["values"]) == 60
    assert result["other_count"] == 0


async def test_obs_column_values_caps_string_columns_before_reading(generated, monkeypatch):
    monkeypatch.setattr(queries, "MAX_STRING_COLUMN_CELLS", 100)
    _forbid_reads(monkeypatch, generated)
    entry = _entry({"name": "barcode", "dtype": "string", "cardinality": None})
    with pytest.raises(QueryError, match="120 cells"):
        await queries.obs_column_values(generated, "barcode", entry=entry)


async def test_obs_column_values_caps_string_columns_without_metadata(generated, monkeypatch):
    monkeypatch.setattr(queries, "MAX_STRING_COLUMN_CELLS", 100)
    with pytest.raises(QueryError, match="120 cells"):
        await queries.obs_column_values(generated, "barcode")
    assert "barcode" not in generated._obs_cache


async def test_gene_expression_size_check_runs_before_reading_group_by(pbmc, monkeypatch):
    monkeypatch.setattr(queries, "MAX_X_COLUMN_CELLS", 100)
    _forbid_reads(monkeypatch, pbmc)
    with pytest.raises(QueryError, match="per-cell reads are limited"):
        await queries.gene_expression(pbmc, "CD79A", group_by="louvain")


async def test_top_genes_size_check_runs_before_reading_obs_column(pbmc, monkeypatch):
    monkeypatch.setattr(queries, "MAX_X_SCAN_ELEMENTS", 1000)
    _forbid_reads(monkeypatch, pbmc)
    with pytest.raises(QueryError, match="exceeds this server's limit"):
        await queries.top_genes(pbmc, "louvain", "B cells")


async def test_top_genes_unknown_column_on_unscannable_dataset(pbmc, monkeypatch):
    monkeypatch.setattr(queries, "MAX_X_SCAN_ELEMENTS", 1000)
    with pytest.raises(QueryError, match="'nope' not found"):
        await queries.top_genes(pbmc, "nope", "B cells")


async def test_gene_expression_flags_a_shared_symbol(generated):
    result = await queries.gene_expression(generated, "HERC3")
    assert result["gene"] == "HERC3"
    assert result["id"] == "ENSG00000287542"
    assert "ENSG00000138641" in result["note"]


async def test_gene_expression_by_id_of_a_shared_symbol_has_no_note(generated):
    result = await queries.gene_expression(generated, "ENSG00000138641")
    assert (result["gene"], result["id"]) == ("HERC3", "ENSG00000138641")
    assert "note" not in result


async def test_gene_expression_unique_symbol_has_no_id(generated):
    result = await queries.gene_expression(generated, "CD3E")
    assert "id" not in result and "note" not in result


async def test_top_genes_adds_ids_only_for_shared_symbols(generated):
    result = await queries.top_genes(generated, "cell_type", "T", n=3)
    by_id = {g.get("id"): g["symbol"] for g in result["genes"]}
    assert by_id == {"ENSG00000287542": "HERC3", "ENSG00000138641": "HERC3", None: "CD3E"}


PER_CELL_IDS = {"name": "cluster", "dtype": "categorical", "cardinality": 2_525_363}


async def test_group_by_refuses_per_cell_ids_before_reading(generated, monkeypatch):
    _forbid_reads(monkeypatch, generated)
    with pytest.raises(QueryError, match=r"2,525,363 distinct values.*cell-explorer\.cbioportal\.org/view\?dataset=generated"):
        await queries.gene_expression(generated, "CD3E", group_by="cluster", entry=_entry(PER_CELL_IDS))


async def test_explorer_link_encodes_the_slug(generated, monkeypatch):
    # Encoded like the frontend's encodeURIComponent, so "/" becomes %2F too.
    monkeypatch.setattr(generated, "slug", "a b/c")
    with pytest.raises(QueryError, match=r"/view\?dataset=a%20b%2Fc$"):
        await queries.obs_column_values(generated, "cluster", entry=_entry(PER_CELL_IDS))


async def test_top_genes_refuses_per_cell_ids_before_reading(generated, monkeypatch):
    _forbid_reads(monkeypatch, generated)
    with pytest.raises(QueryError, match="2,525,363 distinct values"):
        await queries.top_genes(generated, "cluster", "c00", entry=_entry(PER_CELL_IDS))


async def test_group_by_refuses_numeric_column_before_reading(pbmc, monkeypatch):
    _forbid_reads(monkeypatch, pbmc)
    entry = _entry({"name": "n_counts", "dtype": "numeric", "cardinality": None})
    with pytest.raises(QueryError, match="not categorical"):
        await queries.gene_expression(pbmc, "CD79A", group_by="n_counts", entry=entry)


async def test_group_by_without_metadata_does_not_cache_refused_columns(generated, monkeypatch):
    monkeypatch.setattr(queries, "MAX_DISTINCT_VALUES", 59)
    with pytest.raises(QueryError, match="60 distinct values"):
        await queries.gene_expression(generated, "CD3E", group_by="cluster")
    with pytest.raises(QueryError, match="not categorical"):
        await queries.gene_expression(generated, "CD3E", group_by="barcode")
    assert "cluster" not in generated._obs_cache
    assert "barcode" not in generated._obs_cache


async def test_dataset_info(strata_tiny):
    entry = {
        "name": "Strata tiny",
        "metadata": {"obs_columns": [{"name": "cell_type", "dtype": "categorical", "cardinality": 3, "values": ["A", "B", "C"]}]},
    }
    info = await queries.dataset_info(strata_tiny, entry)
    assert (info["n_cells"], info["n_genes"]) == (50, 10)
    assert info["fast_group_by_columns"] == ["cell_type"]
    cell_type = next(c for c in info["obs_columns"] if c["name"] == "cell_type")
    # Counts only; obs_column_values lists the values on demand.
    assert cell_type == {"name": "cell_type", "dtype": "categorical", "n_categories": 3}


async def test_dataset_info_reports_descriptors_from_the_entry(generated):
    generated.use_symbol_column("feature_name")
    entry = {"metadata": {"descriptors": {"x_value_type": "log_normalized", "gene_symbol_column": "feature_name"}}}
    info = await queries.dataset_info(generated, entry)
    assert info["x_value_type"] == "log_normalized"
    assert info["gene_symbol_column"] == "feature_name"


async def test_dataset_info_without_descriptors(generated):
    for entry in ({}, {"metadata": None}, {"metadata": {}}):
        generated.use_symbol_column(None)
        info = await queries.dataset_info(generated, entry)
        assert info["x_value_type"] == "unknown"
        assert info["gene_symbol_column"] is None


async def test_use_symbol_column_change_rebuilds_the_gene_lookup(generated):
    # Without a column, genes are named by var index (Ensembl IDs).
    generated.use_symbol_column(None)
    ids = [m["symbol"] for m in (await queries.search_genes(generated, "ENSG00000198851"))["matches"]]
    assert ids == ["ENSG00000198851"]
    assert (await queries.search_genes(generated, "CD3E"))["matches"] == []

    generated.use_symbol_column("feature_name")
    assert [m["symbol"] for m in (await queries.search_genes(generated, "CD3E"))["matches"]] == ["CD3E"]
    assert await generated.symbol_column() == "feature_name"
    assert await generated.genes_sharing_symbol(0) == [1]  # HERC3 shared by two IDs

    generated.use_symbol_column(None)
    assert await generated.genes_sharing_symbol(0) == []
    assert await generated.symbol_column() is None


async def test_use_symbol_column_same_value_keeps_the_lookup(generated):
    generated.use_symbol_column("feature_name")
    await generated.gene_symbols()
    lookup = generated._gene_lookup
    generated.use_symbol_column("feature_name")
    assert generated._gene_lookup is lookup
