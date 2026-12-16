"""Which ontology, allowed terms and placeholders each schema field uses.

Pure data: no I/O. Ontology names must be in ``releases.ONTOLOGY_NAMES``.
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class FieldReference:
    field: str
    ontologies: tuple[str, ...]
    # Allowed = strict descendants of root; None = every term of the ontologies.
    root: str | None
    # When set, allowed = exactly these ids.
    only: tuple[str, ...] = ()
    # Allowed in addition to root descendants.
    extra: tuple[str, ...] = ()
    placeholders: tuple[str, ...] = ("unknown",)


FIELD_REFERENCES: dict[str, FieldReference] = {
    "cell_type": FieldReference(
        field="cell_type",
        ontologies=("CL",),
        root="CL:0000000",
    ),
    "tissue": FieldReference(
        field="tissue",
        ontologies=("UBERON",),
        root="UBERON:0001062",
    ),
    "disease": FieldReference(
        field="disease",
        ontologies=("MONDO", "PATO"),
        root="MONDO:0000001",
        extra=("PATO:0000461",),
    ),
    "assay": FieldReference(
        field="assay",
        ontologies=("EFO",),
        root="EFO:0002694",
    ),
    "organism": FieldReference(
        field="organism",
        ontologies=(),
        root=None,
        only=("NCBITaxon:9606", "NCBITaxon:10090"),
        placeholders=(),
    ),
    "cancer_type": FieldReference(
        field="cancer_type",
        ontologies=("OncoTree",),
        root=None,
        placeholders=("unknown", "na"),
    ),
    "sex": FieldReference(
        field="sex",
        ontologies=("PATO",),
        root=None,
        only=("PATO:0000383", "PATO:0000384"),
    ),
    "development_stage": FieldReference(
        field="development_stage",
        ontologies=("HsapDv", "MmusDv"),
        root=None,
    ),
}

ORGANISM_LABELS: dict[str, str] = {
    "NCBITaxon:9606": "Homo sapiens",
    "NCBITaxon:10090": "Mus musculus",
}

# Common names, so a term search for "human" or "mouse" finds the organism.
ORGANISM_SYNONYMS: dict[str, tuple[str, ...]] = {
    "NCBITaxon:9606": ("human",),
    "NCBITaxon:10090": ("mouse",),
}


def field_reference(field: str) -> FieldReference | None:
    """Registry entry for a schema field; None for ``is_primary`` and custom fields."""
    return FIELD_REFERENCES.get(field)
