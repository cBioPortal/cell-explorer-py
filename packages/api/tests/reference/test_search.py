from cell_explorer_api.reference.files import read_ontology
from cell_explorer_api.reference.search import allowed_term, field_index, search_terms


def test_exact_label_first():
    assert search_terms("cell_type", "T cell")[0].term_id == "CL:0000084"


def test_synonym_match_reports_synonym():
    hit = next(h for h in search_terms("cell_type", "T lymphocyte") if h.term_id == "CL:0000084")
    assert hit.matched == "T lymphocyte"


def test_search_by_id_is_case_insensitive():
    assert search_terms("cell_type", " cl:0000084 ")[0].term_id == "CL:0000084"


def test_search_never_returns_other_fields_terms():
    assert search_terms("tissue", "CL:0000084") == []
    assert all(h.term_id.startswith("UBERON:") for h in search_terms("tissue", "cell"))


def test_root_and_deprecated_excluded():
    assert allowed_term("cell_type", "CL:0000000") is None
    dep = next(t for t in read_ontology("CL").values() if t.deprecated)
    assert allowed_term("cell_type", dep.term_id) is None


def test_disease_allows_normal_only_from_pato():
    assert allowed_term("disease", "PATO:0000461").label == "normal"
    assert allowed_term("disease", "PATO:0000383") is None


def test_sex_and_organism_are_fixed():
    assert {e.term_id for e in field_index("sex")} == {"PATO:0000383", "PATO:0000384"}
    assert search_terms("organism", "mus")[0].term_id == "NCBITaxon:10090"


def test_cancer_type_by_code():
    assert search_terms("cancer_type", "hgsoc")[0].term_id == "HGSOC"


def test_development_stage_spans_both_ontologies():
    assert {e.ontology for e in field_index("development_stage")} == {"HsapDv", "MmusDv"}


def test_limit():
    assert len(search_terms("tissue", "gland", limit=5)) == 5
