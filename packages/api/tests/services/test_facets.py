import dataclasses

import pytest

from cell_explorer_api.services.facets import (
    ColumnFacts, FacetDefinition, FacetMappingError, is_eligible, resolve_dataset_facets,
    validate_facet_columns,
)

# The four seeded filters, as load_filters returns them.
DEFS = (
    FacetDefinition("tissue", "Tissue", 10, "tissue", ("organ", "tissue_site")),
    FacetDefinition("cell_type", "Cell type", 20, "cell_type", ("celltype", "author_cell_type")),
    FacetDefinition("disease", "Disease", 30, "disease", ("condition",)),
    FacetDefinition("assay", "Assay", 40, "assay", ()),
)


def cat(name, n=5): return ColumnFacts(name, "categorical", n)


def resolve(columns, facet_columns):
    return resolve_dataset_facets(columns, facet_columns, DEFS)


def test_eligibility():
    assert is_eligible("cell_type", "categorical", 100)
    assert not is_eligible("cell_type", "categorical", 101)
    assert not is_eligible("cell_type", "categorical", None)
    assert not is_eligible("total_counts", "numeric", None)
    assert not is_eligible("cell_type_ontology_term_id", "categorical", 5)
    assert not is_eligible("cell_type", None, None)

def test_auto_matches_only_the_exact_canonical_name():
    cols = [cat("cell_type"), cat("author_cell_type"), cat("Tissue"), cat("organ"), cat("condition")]
    assert resolve(cols, {}) == {"cell_type": "cell_type"}

def test_auto_skips_ineligible_canonical():
    assert resolve([cat("cell_type", 5000), cat("author_cell_type")], None) == {}

def test_set_column_overrides_auto():
    cols = [cat("cell_type"), cat("author_cell_type")]
    assert resolve(cols, {"cell_type": "author_cell_type"}) == {"author_cell_type": "cell_type"}

def test_none_blocks_the_filter():
    assert resolve([cat("disease")], {"disease": None}) == {}

def test_set_column_missing_feeds_nothing():
    assert resolve([cat("cell_type")], {"cell_type": "gone"}) == {}

def test_set_column_no_longer_eligible_feeds_nothing():
    assert resolve([cat("author_cell_type", 500)], {"cell_type": "author_cell_type"}) == {}

def test_set_column_wins_over_auto_for_the_same_column():
    # Tissue set to `cell_type`: Cell type's auto must not also take it.
    assert resolve([cat("cell_type")], {"tissue": "cell_type"}) == {"cell_type": "tissue"}

def test_unknown_keys_are_ignored():
    assert resolve([cat("sex")], {"sex": "sex"}) == {}

def test_auto_without_column_facts_matches_canonical_name():
    cols = [ColumnFacts("tissue", None, None), ColumnFacts("author_cell_type", None, None)]
    assert resolve(cols, {}) == {"tissue": "tissue"}

def test_resolver_uses_the_definitions_it_is_given():
    grade = FacetDefinition("grade", "Grade", 50, "grade", ())
    cols = [cat("tissue"), cat("grade")]
    assert resolve_dataset_facets(cols, {}, (*DEFS, grade)) == {
        "tissue": "tissue", "grade": "grade",
    }

def test_a_definition_not_passed_tags_nothing():
    # Turned-off filters are not loaded, so their auto and set columns stay untagged.
    without_disease = tuple(d for d in DEFS if d.key != "disease")
    cols = [cat("disease"), cat("condition")]
    assert resolve_dataset_facets(cols, {}, without_disease) == {}
    assert resolve_dataset_facets(cols, {"disease": "condition"}, without_disease) == {}

def test_auto_skips_a_column_a_turned_off_filter_holds():
    # Disease is off but still set to `cell_type`: Cell type's auto must not take it,
    # matching the admin picker, which shows the column as used by Disease (off).
    without_disease = tuple(d for d in DEFS if d.key != "disease")
    cols = [cat("cell_type"), cat("tissue")]
    assert resolve_dataset_facets(cols, {"disease": "cell_type"}, without_disease) == {
        "tissue": "tissue",
    }


# --- validate_facet_columns ---

FACTS = {
    "cell_type": {"dtype": "categorical", "cardinality": 3},
    "author_cell_type": {"dtype": "categorical", "cardinality": 3},
    "condition": {"dtype": "categorical", "cardinality": 3},
    "barcode": {"dtype": "categorical", "cardinality": 5000},
}
# Disease turned off.
ALL = tuple(dataclasses.replace(d, enabled=d.key != "disease") for d in DEFS)


def validate(value, stored, obs_facets=FACTS):
    return validate_facet_columns(value, obs_facets, ALL, stored)


def rejects(message, value, stored, obs_facets=FACTS):
    with pytest.raises(FacetMappingError) as exc:
        validate(value, stored, obs_facets)
    assert str(exc.value) == message


def test_validate_rejects_unknown_key():
    rejects("unknown filter: sex", {"sex": "condition"}, {})

def test_validate_keeps_turned_off_keys_the_request_omits():
    assert validate({"cell_type": "author_cell_type"}, {"disease": "condition", "tissue": None}) == {
        "cell_type": "author_cell_type", "disease": "condition",
    }

def test_validate_accepts_a_turned_off_key_unchanged():
    assert validate({"disease": "condition"}, {"disease": "condition"}) == {"disease": "condition"}
    assert validate({"disease": None}, {"disease": None}) == {"disease": None}

def test_validate_rejects_changing_a_turned_off_key():
    rejects("Disease is turned off", {"disease": "cell_type"}, {"disease": "condition"})
    rejects("Disease is turned off", {"disease": None}, {"disease": "condition"})
    rejects("Disease is turned off", {"disease": None}, {})

def test_validate_rejects_a_column_held_by_a_turned_off_filter():
    rejects(
        "a column can feed only one filter: condition (used by Disease, turned off)",
        {"tissue": "condition"}, {"disease": "condition"},
    )

def test_validate_rejects_one_column_for_two_enabled_filters():
    rejects(
        "a column can feed only one filter: cell_type",
        {"tissue": "cell_type", "cell_type": "cell_type"}, {},
    )

def test_validate_does_not_recheck_turned_off_columns():
    # A turned-off filter's stored column is kept as is, even before a harvest
    # or after the column stopped being eligible.
    assert validate({}, {"disease": "barcode"}) == {"disease": "barcode"}
    assert validate({"tissue": None}, {"disease": "gone"}, obs_facets=None) == {
        "tissue": None, "disease": "gone",
    }

def test_validate_still_requires_refresh_for_enabled_columns():
    rejects("refresh this dataset's metadata first", {"tissue": "condition"}, {}, obs_facets=None)

def test_validate_still_checks_eligibility_for_enabled_columns():
    rejects("barcode is not a categorical column with recorded values", {"tissue": "barcode"}, {})

def test_validate_replaces_enabled_keys_the_request_omits():
    assert validate({}, {"cell_type": "author_cell_type"}) == {}
