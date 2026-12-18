import random

import pytest

from cell_explorer_api.reference.convert import (
    convert_obo_graph,
    gene_rows_from_gtf,
    normalise_oncotree,
)

OBO = "http://purl.obolibrary.org/obo/"
PART_OF = OBO + "BFO_0000050"
REPLACED_BY = OBO + "IAO_0100001"


def _n(local, label, **meta):
    node = {"id": OBO + local, "lbl": label, "type": "CLASS"}
    if meta:
        node["meta"] = meta
    return node


def _e(sub, pred, obj):
    return {"sub": OBO + sub, "pred": pred, "obj": OBO + obj}


GRAPH = {
    "nodes": [
        _n("TT_0000001", "root"),
        _n("TT_0000002", "branch"),
        _n("TT_0000003", "organ"),
        _n("TT_0000004", "leaf"),
        _n("TT_0000005", "twig"),
        _n(
            "TT_0000006",
            "obsolete thing",
            deprecated=True,
            basicPropertyValues=[{"pred": REPLACED_BY, "val": OBO + "TT_0000005"}],
        ),
        _n(
            "TT_0000007",
            "gland",
            definition={"val": "A secreting organ."},
            synonyms=[
                {"pred": "hasExactSynonym", "val": "secretory organ"},
                {"pred": "hasRelatedSynonym", "val": "juicer"},
            ],
        ),
        _n("OTHER_0000001", "foreign root"),
        {"id": OBO + "TT_9999999", "type": "PROPERTY", "lbl": "a property"},
    ],
    "edges": [
        _e("TT_0000002", "is_a", "TT_0000001"),
        _e("TT_0000002", "is_a", "OTHER_0000001"),
        _e("TT_0000003", PART_OF, "TT_0000001"),
        _e("TT_0000004", "is_a", "TT_0000002"),
        _e("TT_0000004", PART_OF, "TT_0000003"),
        _e("TT_0000005", "is_a", "TT_0000004"),
        _e("TT_0000005", "is_a", "TT_0000002"),
        _e("TT_0000007", "is_a", "TT_0000003"),
        _e("TT_0000007", "http://purl.obolibrary.org/obo/RO_0002202", "TT_0000001"),
    ],
}


def test_ancestors_follow_is_a_and_part_of():
    t = convert_obo_graph(GRAPH, "TT")
    assert t["TT:0000004"]["ancestors"] == {
        "TT:0000002": 1,
        "TT:0000003": 1,
        "TT:0000001": 2,
    }
    assert t["TT:0000007"]["ancestors"] == {"TT:0000003": 1, "TT:0000001": 2}


def test_shortest_distance_wins():
    # twig reaches root via branch (2) and via leaf -> branch (3)
    assert convert_obo_graph(GRAPH, "TT")["TT:0000005"]["ancestors"]["TT:0000001"] == 2


def test_other_prefix_dropped():
    t = convert_obo_graph(GRAPH, "TT")
    assert all(k.startswith("TT:") for k in t)
    assert "TT:9999999" not in t
    for term in t.values():
        assert all(a.startswith("TT:") for a in term["ancestors"])


def test_exact_synonyms_only():
    t = convert_obo_graph(GRAPH, "TT")
    assert t["TT:0000007"]["synonyms"] == ["secretory organ"]
    assert t["TT:0000001"]["synonyms"] == []


def test_deprecated_and_replaced_by():
    t = convert_obo_graph(GRAPH, "TT")
    assert t["TT:0000006"]["deprecated"] is True
    assert t["TT:0000006"]["replaced_by"] == "TT:0000005"
    assert t["TT:0000001"]["deprecated"] is False
    assert "replaced_by" not in t["TT:0000001"]


def test_description_kept():
    t = convert_obo_graph(GRAPH, "TT")
    assert t["TT:0000007"]["description"] == "A secreting organ."
    assert t["TT:0000001"]["description"] == ""
    assert t["TT:0000007"]["label"] == "gland"


def test_oncotree_sorted():
    nodes = [{"code": c, "name": c.title()} for c in ("BRCA", "AML", "LUAD", "COAD")]
    shuffled = nodes[:]
    random.Random(1).shuffle(shuffled)
    out = normalise_oncotree(shuffled)
    assert [n["code"] for n in out] == ["AML", "BRCA", "COAD", "LUAD"]
    assert out == normalise_oncotree(nodes)


def test_gtf_gene_rows():
    lines = [
        "##description: test",
        'chr1\tHAVANA\tgene\t1\t10\t.\t+\t.\tgene_id "ENSG00000000002.5"; gene_type "lncRNA"; gene_name "B";',
        'chr1\tHAVANA\ttranscript\t1\t10\t.\t+\t.\tgene_id "ENSG00000000002.5"; transcript_id "ENST1.1"; gene_type "lncRNA"; gene_name "B";',
        'chr1\tHAVANA\tgene\t20\t30\t.\t+\t.\tgene_id "ENSG00000000001.12"; gene_type "protein_coding"; gene_name "A";',
    ]
    assert gene_rows_from_gtf(lines) == [
        ("ENSG00000000001", "A", "protein_coding"),
        ("ENSG00000000002", "B", "lncRNA"),
    ]


def test_own_ancestor_reached_only_through_foreign_node_is_kept():
    graph = {
        "nodes": [
            _n("TT_0000001", "top"),
            _n("TT_0000002", "bottom"),
            _n("OTHER_0000009", "bridge"),
        ],
        "edges": [
            _e("TT_0000002", "is_a", "OTHER_0000009"),
            _e("OTHER_0000009", "is_a", "TT_0000001"),
        ],
    }
    t = convert_obo_graph(graph, "TT")
    assert t["TT:0000002"]["ancestors"] == {"TT:0000001": 2}


def test_gtf_gene_line_without_gene_id_raises_naming_line():
    bad = 'chr1\tHAVANA\tgene\t1\t10\t.\t+\t.\tgene_type "lncRNA"; gene_name "B";'
    with pytest.raises(ValueError, match="gene_id") as exc:
        gene_rows_from_gtf([bad])
    assert "gene_type" in str(exc.value)
