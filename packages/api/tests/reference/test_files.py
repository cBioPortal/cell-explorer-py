import hashlib
from pathlib import Path

from cell_explorer_api.reference.files import files_root, read_gene_ids, read_ontology
from cell_explorer_api.reference.releases import REFERENCES


def test_every_reference_file_is_vendored_with_its_checksum():
    for ref in REFERENCES:
        data = (files_root() / ref.filename).read_bytes()
        assert hashlib.sha256(data).hexdigest() == ref.sha256, ref.filename


def test_vendored_data_stays_under_budget():
    total = sum(p.stat().st_size for p in Path(str(files_root())).iterdir())
    assert total < 8_000_000


def test_read_ontology_cl():
    t = read_ontology("CL")["CL:0000084"]
    assert t.label == "T cell" and "T lymphocyte" in t.synonyms
    assert t.ancestors[-1] == "CL:0000000" and not t.deprecated


def test_read_ontology_keeps_deprecation():
    terms = read_ontology("UBERON")
    dep = next(t for t in terms.values() if t.deprecated)
    assert dep.term_id.startswith("UBERON:")


def test_read_oncotree_walks_parents():
    terms = read_ontology("OncoTree")
    assert len(terms) == 898
    hgsoc = terms["HGSOC"]
    assert hgsoc.label == "High-Grade Serous Ovarian Cancer"
    assert "TISSUE" not in hgsoc.ancestors and "OVARY" in hgsoc.ancestors


def test_read_gene_ids():
    human = read_gene_ids("human")
    assert "ENSG00000000003" in human and "ENSG00000000001" not in human
    assert len(human) == 62754
    assert all(i.startswith("ENSMUSG") for i in read_gene_ids("mouse"))
