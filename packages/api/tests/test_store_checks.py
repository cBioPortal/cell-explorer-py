"""Explorable gate and default-view warnings."""

from datetime import datetime, timezone

from cell_explorer_api.db.models import DatasetStoreMetadata
from cell_explorer_api.services.store_checks import default_view_warnings, explorable_problems


def _meta(**over) -> DatasetStoreMetadata:
    fields = dict(
        store_id="00000000-0000-0000-0000-000000000001",
        n_obs=12,
        n_vars=5,
        x_encoding="array",
        obsm_keys=["X_umap"],
        obsm_ncols={"X_umap": 2},
        obs_columns=["cell_type"],
        obs_facets={"cell_type": {"dtype": "categorical", "cardinality": 2, "values": ["T", "B"]}},
        fetched_at=datetime.now(timezone.utc),
        status="ok",
    )
    fields.update(over)
    return DatasetStoreMetadata(**fields)


def test_explorable_ok():
    assert explorable_problems(_meta()) == []


def test_explorable_not_harvested():
    assert explorable_problems(None) == ["not harvested"]
    assert explorable_problems(_meta(fetched_at=None, status="ok")) == ["not harvested"]


def test_explorable_last_harvest_failed():
    # failed after an earlier success
    assert explorable_problems(_meta(status="error")) == ["last harvest failed"]
    # first harvest failed
    assert explorable_problems(_meta(fetched_at=None, status="error")) == ["last harvest failed"]


def test_explorable_no_cells():
    assert explorable_problems(_meta(n_obs=0)) == ["no cells"]


def test_explorable_no_genes():
    assert explorable_problems(_meta(n_vars=0)) == ["no genes"]


def test_explorable_no_x():
    assert explorable_problems(_meta(x_encoding=None)) == ["no expression matrix (X)"]


def test_explorable_any_2d_embedding_is_enough():
    # One key's size unknown does not matter once another is known to be 2-D.
    meta = _meta(obsm_keys=["X_pca", "X_umap", "X_spatial"], obsm_ncols={"X_pca": 1, "X_umap": 2})
    assert explorable_problems(meta) == []


def test_explorable_no_embedding():
    assert explorable_problems(_meta(obsm_keys=["X_pca"], obsm_ncols={"X_pca": 1})) == [
        "no 2-D embedding in obsm"
    ]
    assert explorable_problems(_meta(obsm_keys=[], obsm_ncols={})) == ["no 2-D embedding in obsm"]


def test_explorable_embedding_sizes_unknown():
    # Rows copied by the metadata-per-store migration have keys but no sizes yet.
    unknown = ["embedding sizes unknown — refresh metadata"]
    assert explorable_problems(_meta(obsm_keys=["X_umap"], obsm_ncols={})) == unknown
    meta = _meta(obsm_keys=["X_pca", "X_umap"], obsm_ncols={"X_pca": 1})
    assert explorable_problems(meta) == unknown


def test_explorable_problems_in_order():
    problems = explorable_problems(
        _meta(n_obs=0, n_vars=0, x_encoding=None, obsm_keys=[], obsm_ncols={})
    )
    assert problems == [
        "no cells",
        "no genes",
        "no expression matrix (X)",
        "no 2-D embedding in obsm",
    ]


def test_default_view_no_warnings_when_consistent():
    view = {"colorBy": "category", "category": "cell_type", "highlightedCategories": ["T"]}
    assert default_view_warnings(view, _meta(), None) == []


def test_default_view_warns_missing_category_column():
    warnings = default_view_warnings({"colorBy": "category", "category": "nope"}, _meta(), None)
    assert len(warnings) == 1 and "nope" in warnings[0]


def test_default_view_warns_missing_labels_column():
    warnings = default_view_warnings({"categoryLabelsObsColumn": "nope"}, _meta(), None)
    assert len(warnings) == 1 and "nope" in warnings[0]


def test_default_view_warns_unknown_highlighted_value():
    view = {"colorBy": "category", "category": "cell_type", "highlightedCategories": ["T", "Z"]}
    warnings = default_view_warnings(view, _meta(), None)
    assert len(warnings) == 1 and "Z" in warnings[0] and "T," not in warnings[0]


def test_default_view_skips_highlighted_check_without_recorded_values():
    meta = _meta(obs_facets={"cell_type": {"dtype": "categorical", "cardinality": 900, "values": None}})
    view = {"colorBy": "category", "category": "cell_type", "highlightedCategories": ["Z"]}
    assert default_view_warnings(view, meta, None) == []


def test_default_view_gene_checked_against_names():
    assert default_view_warnings({"colorBy": "gene", "gene": "TP53"}, _meta(), {"TP53"}) == []
    warnings = default_view_warnings({"colorBy": "gene", "gene": "TP53"}, _meta(), {"EGFR"})
    assert len(warnings) == 1 and "TP53" in warnings[0]


def test_default_view_gene_unchecked_when_names_unavailable():
    warnings = default_view_warnings({"colorBy": "gene", "gene": "TP53"}, _meta(), None)
    assert warnings == ["could not check gene: store genes unavailable"]


def test_default_view_none_has_no_warnings():
    assert default_view_warnings(None, None, None) == []
