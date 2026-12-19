"""The field resolver: bindings + harvested columns -> per-field results.

Ports every case of the former facet resolver tests (resolver and mapping
rules) to `resolve_bindings`; bindings map field key -> (source_column, constant),
an absent key is auto.
"""

import dataclasses
import uuid

from cell_explorer_api.db.models import (
    Dataset, DatasetFieldBinding, DatasetStore, Datasource, DatasourceType,
)
from cell_explorer_api.db.models import Field, Filter
from cell_explorer_api.services.fields import (
    ColumnFacts, FieldDef, Resolved, column_tags, filter_values, is_eligible, load_all_bindings,
    load_bindings, load_fields, resolve_bindings,
)


def fd(key, order=None, enabled=True, canonical=None, suggested=(), kind="schema"):
    return FieldDef(key, key.replace("_", " ").capitalize(), kind, canonical or key,
                    tuple(suggested), order, enabled)


# The four seeded filters, then the other schema fields by key, as load_fields returns them.
FILTERS = (
    fd("tissue", 10, suggested=("organ", "tissue_site")),
    fd("cell_type", 20, suggested=("celltype", "author_cell_type")),
    fd("disease", 30, suggested=("condition",)),
    fd("assay", 40),
)
OTHERS = (
    fd("cancer_type"), fd("development_stage"), fd("donor_id"),
    fd("is_primary", canonical="is_primary_data"), fd("organism"), fd("sample_id"), fd("sex"),
)
FIELDS = FILTERS + OTHERS
# Disease turned off.
DISEASE_OFF = tuple(dataclasses.replace(f, filter_enabled=f.key != "disease") for f in FIELDS)


def cat(name, n=5, values=None):
    return ColumnFacts(name, "categorical", n, tuple(values) if values is not None else None)


def resolve(columns, bindings, fields=FIELDS):
    return resolve_bindings(columns, bindings, fields)


def tags(columns, bindings, fields=FIELDS):
    return column_tags(resolve(columns, bindings, fields), fields)


# --- ported resolver cases ---

def test_ontology_term_id_column_can_feed_a_field():
    assert is_eligible("cell_type_ontology_term_id", "categorical", 5)


def test_eligibility():
    assert is_eligible("cell_type", "categorical", 1000)
    assert not is_eligible("cell_type", "categorical", 1001)
    assert not is_eligible("cell_type", "categorical", None)
    assert not is_eligible("total_counts", "numeric", None)
    assert not is_eligible("cell_type", None, None)

def test_auto_matches_only_the_exact_canonical_name():
    cols = [cat("cell_type"), cat("author_cell_type"), cat("Tissue"), cat("organ"), cat("condition")]
    assert tags(cols, {}) == {"cell_type": "cell_type"}

def test_auto_skips_ineligible_canonical():
    cols = [cat("cell_type", 5000), cat("author_cell_type")]
    assert tags(cols, {}) == {}
    assert resolve(cols, {})["cell_type"] == Resolved("cell_type", "auto", None, None, None, None)

def test_set_column_overrides_auto():
    cols = [cat("cell_type"), cat("author_cell_type", values=["T", "B"])]
    assert tags(cols, {"cell_type": ("author_cell_type", None)}) == {"author_cell_type": "cell_type"}
    assert resolve(cols, {"cell_type": ("author_cell_type", None)})["cell_type"] == Resolved(
        "cell_type", "column", "author_cell_type", None, ["T", "B"], None,
    )

def test_none_blocks_the_filter():
    assert tags([cat("disease")], {"disease": (None, None)}) == {}
    assert resolve([cat("disease")], {"disease": (None, None)})["disease"] == Resolved(
        "disease", "none", None, None, None, None,
    )

def test_set_column_missing_feeds_nothing():
    assert tags([cat("cell_type")], {"cell_type": ("gone", None)}) == {}
    assert resolve([cat("cell_type")], {"cell_type": ("gone", None)})["cell_type"] == Resolved(
        "cell_type", "column", "gone", None, None, "missing",
    )

def test_set_column_no_longer_eligible_feeds_nothing():
    cols = [cat("author_cell_type", 1500)]
    assert tags(cols, {"cell_type": ("author_cell_type", None)}) == {}
    assert resolve(cols, {"cell_type": ("author_cell_type", None)})["cell_type"] == Resolved(
        "cell_type", "column", "author_cell_type", None, None, "ineligible",
    )

def test_set_column_wins_over_auto_for_the_same_column():
    # Tissue set to `cell_type`: Cell type's auto must not also take it.
    resolved = resolve([cat("cell_type")], {"tissue": ("cell_type", None)})
    assert column_tags(resolved, FIELDS) == {"cell_type": "tissue"}
    assert resolved["cell_type"].column is None

def test_unknown_keys_are_ignored():
    # A binding for a field not passed in tags and resolves nothing.
    resolved = resolve([cat("grade")], {"grade": ("grade", None)})
    assert "grade" not in resolved
    assert column_tags(resolved, FIELDS) == {}
    # `sex` is a schema field but not a filter: resolved, never tagged.
    resolved = resolve([cat("sex")], {"sex": ("sex", None)})
    assert resolved["sex"].column == "sex"
    assert column_tags(resolved, FIELDS) == {}

def test_auto_without_column_facts_matches_canonical_name():
    cols = [ColumnFacts("tissue", None, None), ColumnFacts("author_cell_type", None, None)]
    assert tags(cols, {}) == {"tissue": "tissue"}

def test_resolver_uses_the_fields_it_is_given():
    grade = fd("grade", 50, kind="custom")
    cols = [cat("tissue"), cat("grade")]
    assert tags(cols, {}, (*FILTERS, grade, *OTHERS)) == {"tissue": "tissue", "grade": "grade"}

def test_a_turned_off_filter_tags_nothing():
    cols = [cat("disease"), cat("condition")]
    assert tags(cols, {}, DISEASE_OFF) == {}
    assert tags(cols, {"disease": ("condition", None)}, DISEASE_OFF) == {}

def test_auto_skips_a_column_a_turned_off_filter_holds():
    # Disease is off but still set to `cell_type`: Cell type's auto must not take it.
    cols = [cat("cell_type"), cat("tissue")]
    resolved = resolve(cols, {"disease": ("cell_type", None)}, DISEASE_OFF)
    assert column_tags(resolved, DISEASE_OFF) == {"tissue": "tissue"}
    assert resolved["cell_type"].column is None
    assert resolved["disease"].column == "cell_type"


# --- ported mapping rules (the former mapping validator), as resolver behaviour ---

def test_binding_for_an_unknown_field_still_holds_its_column():
    # Today's rule: any mapped column is held, whatever key maps it.
    assert tags([cat("cell_type")], {"grade": ("cell_type", None)}) == {}

def test_turned_off_filter_keeps_its_binding():
    cols = [cat("condition", values=["x"])]
    resolved = resolve(cols, {"disease": ("condition", None)}, DISEASE_OFF)
    assert resolved["disease"] == Resolved("disease", "column", "condition", None, ["x"], None)
    assert filter_values(resolved, DISEASE_OFF) == {}

def test_turned_off_filter_keeps_a_none_binding():
    assert resolve([cat("disease")], {"disease": (None, None)}, DISEASE_OFF)["disease"].state == "none"

def test_turning_a_filter_off_does_not_change_its_resolution():
    cols = [cat("disease"), cat("condition"), cat("tissue")]
    for bindings in ({}, {"disease": ("condition", None)}, {"disease": (None, None)}):
        assert resolve(cols, bindings, DISEASE_OFF) == resolve(cols, bindings, FIELDS)

def test_a_column_a_turned_off_filter_holds_feeds_one_field():
    cols = [cat("condition")]
    resolved = resolve(cols, {"tissue": ("condition", None), "disease": ("condition", None)},
                       DISEASE_OFF)
    assert resolved["tissue"].column == "condition"
    assert resolved["disease"].column is None

def test_one_column_never_feeds_two_explicit_bindings():
    # The first in fields order keeps it.
    resolved = resolve([cat("cell_type")], {"tissue": ("cell_type", None),
                                            "cell_type": ("cell_type", None)})
    assert column_tags(resolved, FIELDS) == {"cell_type": "tissue"}
    assert resolved["cell_type"] == Resolved("cell_type", "column", None, None, None, None)

def test_turned_off_binding_is_not_rechecked_but_reports_its_problem():
    resolved = resolve([cat("barcode", 5000)], {"disease": ("barcode", None)}, DISEASE_OFF)
    assert resolved["disease"].problem == "ineligible"
    resolved = resolve([], {"disease": ("gone", None)}, DISEASE_OFF)
    assert resolved["disease"].problem == "missing"

def test_set_column_before_any_harvest_is_missing():
    assert resolve([], {"tissue": ("condition", None)})["tissue"].problem == "missing"

def test_set_column_that_is_not_categorical_is_ineligible():
    resolved = resolve([ColumnFacts("barcode", "numeric", None)], {"tissue": ("barcode", None)})
    assert resolved["tissue"].problem == "ineligible"
    assert column_tags(resolved, FIELDS) == {}

def test_absent_binding_is_auto():
    resolved = resolve([cat("cell_type")], {})
    assert resolved["cell_type"].state == "auto"
    assert resolved["cell_type"].column == "cell_type"


# --- new cases ---

def test_constant_binding():
    resolved = resolve([cat("organism")], {"organism": (None, "Homo sapiens")})
    assert resolved["organism"] == Resolved(
        "organism", "constant", None, "Homo sapiens", ["Homo sapiens"], None,
    )

def test_one_column_one_field():
    gender_custom = fd("gender_custom", canonical="gender_col", kind="custom")
    fields = (*FIELDS, gender_custom)
    resolved = resolve([cat("gender_col")], {"sex": ("gender_col", None)}, fields)
    assert resolved["sex"].column == "gender_col"
    assert resolved["gender_custom"] == Resolved("gender_custom", "auto", None, None, None, None)

    # Duplicate canonical: a filter field wins over a non-filter field.
    gender = fd("gender", 50, canonical="sex", kind="custom")
    fields = (*FILTERS, gender, *OTHERS)
    resolved = resolve([cat("sex")], {}, fields)
    assert resolved["gender"].column == "sex"
    assert resolved["sex"].column is None
    assert column_tags(resolved, fields) == {"sex": "gender"}

def test_unharvested_dataset():
    bindings = {"tissue": ("organ", None), "organism": (None, "Homo sapiens"),
                "disease": (None, "Healthy")}
    resolved = resolve([], bindings)
    assert resolved["cell_type"] == Resolved("cell_type", "auto", None, None, None, None)
    assert resolved["tissue"] == Resolved("tissue", "column", "organ", None, None, "missing")
    assert resolved["organism"].values == ["Homo sapiens"]
    assert filter_values(resolved, FIELDS) == {"disease": ["Healthy"]}
    assert column_tags(resolved, FIELDS) == {}

def test_filter_values_only_enabled_filters():
    cols = [cat("tissue", values=["lung"]), cat("condition", values=["CRC"]),
            ColumnFacts("assay", None, None), cat("cell_type", values=[])]
    bindings = {"disease": ("condition", None), "organism": (None, "Homo sapiens")}
    resolved = resolve(cols, bindings, DISEASE_OFF)
    assert filter_values(resolved, DISEASE_OFF) == {"tissue": ["lung"]}
    assert filter_values(resolved, FIELDS) == {"tissue": ["lung"], "disease": ["CRC"]}
    assert list(column_tags(resolved, FIELDS)) == ["tissue", "cell_type", "condition", "assay"]


# --- loading ---

async def test_load_fields_orders_filters_then_other_fields_by_key(filter_db):
    filter_db.add(Field(key="grade", label="Grade", kind="custom", canonical="grade",
                        suggested=["tumour_grade"]))
    await filter_db.flush()
    filter_db.add(Filter(key="grade", order=5, enabled=False))
    await filter_db.commit()

    fields = await load_fields(filter_db)
    assert [f.key for f in fields] == [
        "grade", "tissue", "cell_type", "disease", "assay",
        "cancer_type", "development_stage", "donor_id", "is_primary", "organism",
        "sample_id", "sex",
    ]
    assert fields[0] == FieldDef("grade", "Grade", "custom", "grade", ("tumour_grade",), 5, False)
    assert fields[1] == FieldDef("tissue", "Tissue", "schema", "tissue",
                                 ("organ", "tissue_site"), 10, True)
    assert fields[-3] == FieldDef("organism", "Organism", "schema", "organism", (), None, False)


async def test_load_bindings(filter_db):
    source = Datasource(name="d", type=DatasourceType.S3_CLOUDFRONT, base_url="https://x.test")
    filter_db.add(source)
    await filter_db.flush()
    ids, stores = [], []
    for slug in ("a", "b"):
        ds = Dataset(datasource_id=source.id, name=slug, slug=slug, path=slug)
        filter_db.add(ds)
        await filter_db.flush()
        store = DatasetStore(dataset_id=ds.id, datasource_id=source.id, path=slug, version=1, is_active=True)
        filter_db.add(store)
        await filter_db.flush()
        ids.append(ds.id)
        stores.append(store.id)
    filter_db.add(DatasetFieldBinding(store_id=stores[0], field_key="tissue", source_column="organ"))
    filter_db.add(DatasetFieldBinding(store_id=stores[0], field_key="organism", constant="Homo sapiens"))
    filter_db.add(DatasetFieldBinding(store_id=stores[0], field_key="disease"))
    filter_db.add(DatasetFieldBinding(store_id=stores[1], field_key="tissue", source_column="x"))
    await filter_db.commit()

    assert await load_bindings(filter_db, ids[0]) == {
        "tissue": ("organ", None), "organism": (None, "Homo sapiens"), "disease": (None, None),
    }
    assert await load_bindings(filter_db, uuid.uuid4()) == {}

    missing = uuid.uuid4()
    assert await load_all_bindings(filter_db, [ids[0], ids[1], missing]) == {
        ids[0]: await load_bindings(filter_db, ids[0]),
        ids[1]: {"tissue": ("x", None)},
        missing: {},
    }
    assert await load_all_bindings(filter_db, []) == {}


def test_a_problem_names_the_bound_column_but_never_feeds_a_filter():
    cols = [cat("author_cell_type", 1500, values=["T"])]
    bindings = {"cell_type": ("author_cell_type", None), "tissue": ("gone", None)}
    resolved = resolve(cols, bindings)
    assert (resolved["cell_type"].column, resolved["cell_type"].problem) == (
        "author_cell_type", "ineligible",
    )
    assert (resolved["tissue"].column, resolved["tissue"].problem) == ("gone", "missing")
    assert column_tags(resolved, FIELDS) == {}
    assert filter_values(resolved, FIELDS) == {}
    # A column with a problem is still held: no auto takes it (old harvest: auto would).
    other = fd("other", canonical="old_col", kind="custom")
    resolved = resolve([ColumnFacts("old_col", None, None)], {"tissue": ("old_col", None)},
                       (*FIELDS, other))
    assert resolved["tissue"].problem == "missing"
    assert resolved["other"].column is None


def test_explicit_column_on_an_old_harvest_is_missing():
    # No facts recorded for the column (dtype None): its eligibility is unknown.
    resolved = resolve([ColumnFacts("organ", None, None)], {"tissue": ("organ", None)})
    assert resolved["tissue"] == Resolved("tissue", "column", "organ", None, None, "missing")
    assert column_tags(resolved, FIELDS) == {}
