import pytest

from cell_explorer_api.reference.matching import match_term, normalise


@pytest.mark.parametrize(
    "field,value,expected",
    [
        ("cell_type", "B cells", "CL:0000236"),
        ("cell_type", "NK cells", "CL:0000623"),
        ("cell_type", "CD14+ Monocytes", "CL:0001054"),
        ("cell_type", "Tregs", "CL:0000815"),
        ("cell_type", "T-cells", "CL:0000084"),
        ("cell_type", "Fibroblasts", "CL:0000057"),
        ("cell_type", "pDC", "CL:0000784"),
        ("disease", "colorectal cancer", "MONDO:0005575"),
        ("disease", "colorectal polyp", "MONDO:0021392"),
        ("cancer_type", "COAD", "COAD"),
        ("cancer_type", "coad", "COAD"),
        ("tissue", "Lymph nodes", "UBERON:0000029"),
        ("sex", "Female", "PATO:0000383"),
        ("cell_type", " cl:0000084 ", "CL:0000084"),
    ],
)
def test_match_term(field, value, expected):
    assert match_term(field, value).term_id == expected


def test_normalise():
    assert normalise("CD14+ Monocytes") == "cd14 positive monocyte"
    assert normalise("CD8- T_cells") == "cd8 negative t cell"
    assert normalise("glass") == "glass"


def test_no_match_or_tie_returns_none():
    assert match_term("cell_type", "FCGR3A+ Monocytes") is None
    assert match_term("cell_type", "") is None
    assert match_term("cell_type", "CD8 T cells") is None  # not the "exhausted" synonym
    assert match_term("cell_type", "Mono") is None


def test_generic_extra_words():
    assert match_term("cell_type", "Malignant").term_id == "CL:0001064"
    assert match_term("development_stage", "adult").term_id == "HsapDv:0000258"


def test_disallowed_id_not_matched():
    assert match_term("tissue", "CL:0000084") is None
