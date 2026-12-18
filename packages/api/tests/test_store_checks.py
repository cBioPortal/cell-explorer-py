"""Explorable gate and default-view warnings."""

from datetime import datetime, timezone

from cell_explorer_api.db.models import DatasetStoreMetadata
from cell_explorer_api.services import store_checks
from cell_explorer_api.services.fields import FieldDef, Resolved
from cell_explorer_api.services.store_checks import (
    default_view_warnings,
    explorable_problems,
    store_change_warnings,
)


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
    assert warnings == ["The default view's gene could not be checked: this version's gene list is unavailable."]


def test_default_view_none_has_no_warnings():
    assert default_view_warnings(None, None, None) == []


# --- What switching the active store would change for visitors ---

FIELDS = [
    FieldDef("tissue", "Tissue", "schema", "tissue", (), 10, True),
    FieldDef("cell_type", "Cell type", "schema", "cell_type", ("celltype",), 20, True),
    FieldDef("organism", "Organism", "schema", "organism", (), None, False),
]


def _cat(n: int = 3) -> dict:
    return {"dtype": "categorical", "cardinality": n, "values": None}


def _store_meta(columns: dict, obsm=("X_umap",)) -> DatasetStoreMetadata:
    return _meta(
        obs_columns=list(columns),
        obs_facets=columns,
        obsm_keys=list(obsm),
        obsm_ncols={k: 2 for k in obsm},
    )


ACTIVE = _store_meta({"tissue": _cat(), "cell_type": _cat(), "donor": _cat()})


def test_change_superset_is_silent():
    candidate = _store_meta(
        {"tissue": _cat(), "cell_type": _cat(), "donor": _cat(), "n_counts": {"dtype": "numeric"}},
        obsm=("X_umap", "X_pca"),
    )
    assert store_change_warnings(ACTIVE, candidate, {}, {}, FIELDS) == []


def test_change_warns_field_loses_its_column():
    candidate = _store_meta({"cell_type": _cat(), "donor": _cat(), "organ": _cat()})
    warnings = store_change_warnings(ACTIVE, candidate, {}, {}, FIELDS)
    assert warnings == [
        "The Tissue field would have no column assigned; it reads from column 'tissue' in the live version.",
        "Cell metadata columns in the live version that this version lacks: tissue.",
    ]


def test_change_warns_column_no_longer_usable():
    candidate = _store_meta({"tissue": _cat(1500), "cell_type": _cat(), "donor": _cat()})
    warnings = store_change_warnings(ACTIVE, candidate, {}, {}, FIELDS)
    assert warnings == ["The Tissue field would have no column assigned; it reads from column 'tissue' in the live version."]


def test_change_warns_bound_column_missing():
    active = _store_meta({"tissue": _cat(), "author_cell_type": _cat()})
    candidate = _store_meta({"tissue": _cat(), "cell_type": _cat()})
    bindings = {"cell_type": ("author_cell_type", None)}
    warnings = store_change_warnings(active, candidate, bindings, bindings, FIELDS)
    assert warnings == [
        "The Cell type field would have no column assigned; it reads from column 'author_cell_type' in the live version.",
        "Cell metadata columns in the live version that this version lacks: author_cell_type.",
    ]


def test_change_warns_any_field_not_only_filters():
    active = _store_meta({"tissue": _cat(), "cell_type": _cat(), "organism": _cat()})
    warnings = store_change_warnings(active, _store_meta({}), {}, {}, FIELDS)
    assert warnings[:3] == [
        "The Tissue field would have no column assigned; it reads from column 'tissue' in the live version.", "The Cell type field would have no column assigned; it reads from column 'cell_type' in the live version.",
        "The Organism field would have no column assigned; it reads from column 'organism' in the live version.",
    ]


def test_change_constants_never_warn():
    candidate = _store_meta({"donor": _cat()})
    bindings = {"tissue": (None, "lung"), "cell_type": (None, None)}
    warnings = store_change_warnings(ACTIVE, candidate, bindings, bindings, FIELDS)
    assert warnings == ["Cell metadata columns in the live version that this version lacks: tissue, cell_type."]


def test_change_gaining_a_column_is_silent():
    active = _store_meta({"donor": _cat()})
    assert store_change_warnings(active, ACTIVE, {}, {}, FIELDS) == []


def test_change_warns_field_switching_column(monkeypatch):
    # Today's resolver gives a field the same column in any store that has it;
    # the message is for resolutions that can differ (e.g. suggested-name matching).
    def fake(columns, bindings, fields):
        column = "cell_type" if any(c.name == "donor" for c in columns) else "celltype"
        return {"cell_type": Resolved("cell_type", "auto", column, None, None, None)}

    monkeypatch.setattr(store_checks, "resolve_bindings", fake)
    candidate = _store_meta({"tissue": _cat(), "cell_type": _cat(), "celltype": _cat()})
    warnings = store_change_warnings(
        _store_meta({"tissue": _cat(), "cell_type": _cat(), "celltype": _cat(), "donor": _cat()}),
        candidate, {}, {}, FIELDS,
    )
    assert warnings[0] == "The Cell type field would read from column 'celltype' instead of column 'cell_type'."


def test_change_warns_missing_obs_columns_first_ten():
    many = {f"c{i:02d}": _cat() for i in range(13)}
    active = _store_meta(many)
    candidate = _store_meta({})
    assert store_change_warnings(active, candidate, {}, {}, []) == [
        "Cell metadata columns in the live version that this version lacks: c00, c01, c02, c03, c04, c05, c06, c07, c08, c09, and 3 more."
    ]
    candidate = _store_meta({k: v for k, v in many.items() if k not in ("c03", "c07")})
    assert store_change_warnings(active, candidate, {}, {}, []) == [
        "Cell metadata columns in the live version that this version lacks: c03, c07."
    ]


def test_change_warns_missing_obsm_keys():
    candidate = _store_meta(
        {"tissue": _cat(), "cell_type": _cat(), "donor": _cat()}, obsm=("X_tsne",)
    )
    assert store_change_warnings(ACTIVE, candidate, {}, {}, FIELDS) == [
        "Embeddings in the live version that this version lacks: X_umap."
    ]


def test_change_skipped_without_both_harvests():
    assert store_change_warnings(None, ACTIVE, {}, {}, FIELDS) == []
    assert store_change_warnings(ACTIVE, None, {}, {}, FIELDS) == []
    never = _meta(fetched_at=None, status="error", obs_columns=[], obs_facets={})
    assert store_change_warnings(ACTIVE, never, {}, {}, FIELDS) == []


def test_switch_uses_each_store_links():
    active = _store_meta({"cell_type": _cat(), "CellType": _cat()})
    candidate = _store_meta({"cell_type": _cat(), "CellType": _cat()})
    warnings = store_change_warnings(
        active, candidate,
        {"cell_type": ("cell_type", None)}, {"cell_type": ("CellType", None)}, FIELDS,
    )
    assert warnings == ["The Cell type field would read from column 'CellType' instead of column 'cell_type'."]


def test_switch_to_a_constant():
    active = _store_meta({"org": _cat()})
    candidate = _store_meta({"org": _cat()})
    warnings = store_change_warnings(
        active, candidate,
        {"organism": ("org", None)}, {"organism": (None, "Homo sapiens")}, FIELDS,
    )
    assert warnings == ["The Organism field would read from the constant 'Homo sapiens' instead of column 'org'."]


def _switch(old_link, new_link, cols=None):
    cols = cols or {"org": _cat(), "organism": _cat()}
    return store_change_warnings(
        _store_meta(cols), _store_meta(cols),
        {"organism": old_link}, {"organism": new_link}, FIELDS,
    )


def test_switch_constant_to_column():
    assert _switch((None, "Homo sapiens"), ("org", None)) == [
        "The Organism field would read from column 'org' instead of the constant 'Homo sapiens'."]


def test_switch_constant_to_a_different_constant():
    assert _switch((None, "Homo sapiens"), (None, "Mus musculus")) == [
        "The Organism field would read from the constant 'Mus musculus' instead of the constant 'Homo sapiens'."]


def test_switch_constant_to_nothing():
    assert _switch((None, "Homo sapiens"), (None, None), cols={"donor": _cat()}) == [
        "The Organism field would have no column assigned; it reads from the constant 'Homo sapiens' in the live version."]


def test_same_constant_is_silent():
    assert _switch((None, "Homo sapiens"), (None, "Homo sapiens")) == []
