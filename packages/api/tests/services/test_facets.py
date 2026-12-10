from cell_explorer_api.services.facets import (
    FACET_DEFINITIONS, FACET_KEYS, ColumnFacts, is_eligible, resolve_dataset_facets,
)

def cat(name, n=5): return ColumnFacts(name, "categorical", n)

def test_four_filters_with_canonical_and_suggested_names():
    assert [(d.key, d.canonical, d.suggested) for d in FACET_DEFINITIONS] == [
        ("tissue", "tissue", ("organ", "tissue_site")),
        ("cell_type", "cell_type", ("celltype", "author_cell_type")),
        ("disease", "disease", ("condition",)),
        ("assay", "assay", ()),
    ]
    assert FACET_KEYS == {"tissue", "cell_type", "disease", "assay"}

def test_eligibility():
    assert is_eligible("cell_type", "categorical", 100)
    assert not is_eligible("cell_type", "categorical", 101)
    assert not is_eligible("cell_type", "categorical", None)
    assert not is_eligible("total_counts", "numeric", None)
    assert not is_eligible("cell_type_ontology_term_id", "categorical", 5)
    assert not is_eligible("cell_type", None, None)

def test_auto_matches_only_the_exact_canonical_name():
    cols = [cat("cell_type"), cat("author_cell_type"), cat("Tissue"), cat("organ"), cat("condition")]
    assert resolve_dataset_facets(cols, {}) == {"cell_type": "cell_type"}

def test_auto_skips_ineligible_canonical():
    assert resolve_dataset_facets([cat("cell_type", 5000), cat("author_cell_type")], None) == {}

def test_set_column_overrides_auto():
    cols = [cat("cell_type"), cat("author_cell_type")]
    assert resolve_dataset_facets(cols, {"cell_type": "author_cell_type"}) == {"author_cell_type": "cell_type"}

def test_none_blocks_the_filter():
    assert resolve_dataset_facets([cat("disease")], {"disease": None}) == {}

def test_set_column_missing_feeds_nothing():
    assert resolve_dataset_facets([cat("cell_type")], {"cell_type": "gone"}) == {}

def test_set_column_no_longer_eligible_feeds_nothing():
    assert resolve_dataset_facets([cat("author_cell_type", 500)], {"cell_type": "author_cell_type"}) == {}

def test_set_column_wins_over_auto_for_the_same_column():
    # Tissue set to `cell_type`: Cell type's auto must not also take it.
    assert resolve_dataset_facets([cat("cell_type")], {"tissue": "cell_type"}) == {"cell_type": "tissue"}

def test_unknown_keys_are_ignored():
    assert resolve_dataset_facets([cat("sex")], {"sex": "sex"}) == {}

def test_auto_without_column_facts_matches_canonical_name():
    cols = [ColumnFacts("tissue", None, None), ColumnFacts("author_cell_type", None, None)]
    assert resolve_dataset_facets(cols, {}) == {"tissue": "tissue"}
