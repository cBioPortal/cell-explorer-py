import threading
import time

import pytest

from cell_explorer_api.reference import lookup
from cell_explorer_api.reference.files import read_ontology
from cell_explorer_api.reference.search import allowed_term


def test_search_ontology_whole():
    allowed = {t for t in read_ontology("PATO") if allowed_term("sex", t)}
    other = next(
        t
        for t in read_ontology("PATO").values()
        if not t.deprecated
        and t.label
        and t.term_id not in allowed
        and not any(allowed_term(f, t.term_id) for f in ("disease", "sex"))
    )
    hits = lookup.search_ontology("PATO", other.label)
    assert other.term_id in [h.term_id for h in hits]
    hit = next(h for h in hits if h.term_id == other.term_id)
    assert hit.fields == ()


def test_search_includes_deprecated_marked():
    dep = next(t for t in read_ontology("CL").values() if t.deprecated and t.label)
    hits = lookup.search_ontology("CL", dep.label, limit=50)
    hit = next(h for h in hits if h.term_id == dep.term_id)
    assert hit.deprecated is True


def test_hit_lists_accepting_fields():
    hits = lookup.search_ontology("PATO", "PATO:0000383")
    assert hits[0].term_id == "PATO:0000383"
    assert hits[0].fields == ("sex",)


def test_ontology_index_built_once(monkeypatch):
    lookup._CACHE.clear()
    calls = []
    real = lookup.read_ontology

    def slow(name):
        calls.append(name)
        time.sleep(0.2)
        return real(name)

    monkeypatch.setattr(lookup, "read_ontology", slow)
    threads = [
        threading.Thread(target=lookup.ontology_terms, args=("HsapDv",))
        for _ in range(5)
    ]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert calls == ["HsapDv"]


def test_cached_lookup_does_not_wait_for_a_build():
    lookup.ontology_terms("HsapDv")
    done = threading.Event()

    def cached():
        lookup.ontology_terms("HsapDv")
        done.set()

    with lookup._LOCK:  # another ontology is mid-build
        worker = threading.Thread(target=cached)
        worker.start()
        assert done.wait(2)
    worker.join()


def test_term_detail_parents_resolvable():
    d = lookup.term_detail("CL:0000084")
    assert d.ontology == "CL" and d.label == "T cell"
    assert d.parents
    for p in d.parents:
        assert p.term_id.startswith("CL:")
        assert lookup.term_detail(p.term_id).label == p.label
    assert d.term_url == "http://purl.obolibrary.org/obo/CL_0000084"
    assert "cell_type" in d.fields


def test_term_detail_deprecated_replaced_by():
    dep = next(
        t for t in read_ontology("CL").values() if t.deprecated and t.replaced_by
    )
    d = lookup.term_detail(dep.term_id)
    assert d.deprecated and d.replaced_by == dep.replaced_by


def test_term_detail_oncotree_code():
    d = lookup.term_detail("BRCA")
    assert d.ontology == "OncoTree"
    assert d.label
    assert lookup.search_ontology("OncoTree", "BRCA")[0].term_id == "BRCA"
    assert "cancer_type" in d.fields


def test_term_detail_organism_builtin(monkeypatch):
    monkeypatch.setattr(lookup, "read_ontology", lambda n: pytest.fail("file read"))
    d = lookup.term_detail("NCBITaxon:9606")
    assert d.label == "Homo sapiens" and d.ontology == "NCBITaxon"
    assert d.fields == ["organism"] and d.parents == []


def test_term_detail_unknown_404():
    assert lookup.term_detail("CL:9999999") is None
    assert lookup.term_detail("ZZZ:1") is None
    assert lookup.term_detail("NOPE") is None
