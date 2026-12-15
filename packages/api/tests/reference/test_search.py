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


def test_deprecated_terms_never_returned():
    deprecated = [t for t in read_ontology("CL").values() if t.deprecated and t.label][:20]
    assert deprecated
    for dep in deprecated:
        assert dep.term_id not in {h.term_id for h in search_terms("cell_type", dep.label)}
        assert dep.term_id not in {h.term_id for h in search_terms("cell_type", dep.term_id)}


def test_ties_shorter_label_then_term_id(monkeypatch):
    from cell_explorer_api.reference import search

    def prep(term_id, label):
        e = search.SearchEntry(term_id, label, (), "X")
        return search._Prepared(e, term_id.casefold(), label.casefold(), (),
                                label.casefold(), ())

    rows = (prep("X:3", "alpha cell"), prep("X:2", "alpha"), prep("X:1", "alpha b"),
            prep("X:0", "alpha c"))
    monkeypatch.setattr(search, "_prepared", lambda field: rows)
    # all but X:2 are rank 4 (label starts with); X:2 is rank 1 (equal)
    assert [h.term_id for h in search.search_terms("cell_type", "alpha")] == [
        "X:2", "X:0", "X:1", "X:3"]


def test_tolerant_plural_and_symbol_forms():
    assert search_terms("cell_type", "B cells")[0].term_id == "CL:0000236"
    assert search_terms("cell_type", "CD14+ monocytes")[0].term_id == "CL:0001054"
