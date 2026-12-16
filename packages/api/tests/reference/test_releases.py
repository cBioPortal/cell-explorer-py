from cell_explorer_api.reference.releases import (
    ONTOLOGY_NAMES,
    REFERENCES,
    reference_file,
)


def test_every_reference_has_provenance():
    assert REFERENCES
    for ref in REFERENCES:
        assert ref.full_name and ref.publisher and ref.download_url, ref.name


def test_existing_lookups_unchanged():
    assert reference_file("ontology", "CL").version == "v2026-03-26"
    assert reference_file("genes", "GENCODE", "mouse").version == "vM33"
    assert ONTOLOGY_NAMES == (
        "CL", "UBERON", "MONDO", "EFO", "PATO", "HsapDv", "MmusDv", "OncoTree",
    )
