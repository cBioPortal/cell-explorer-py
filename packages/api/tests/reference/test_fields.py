from cell_explorer_api.reference.fields import FIELD_REFERENCES, field_reference
from cell_explorer_api.reference.releases import ONTOLOGY_NAMES
from cell_explorer_api.services.fields import IDENTIFIER_FIELDS, SCHEMA_FIELDS


def test_registry_covers_ontology_fields():
    assert set(FIELD_REFERENCES) == {
        "cell_type",
        "tissue",
        "disease",
        "assay",
        "organism",
        "cancer_type",
        "sex",
        "development_stage",
    }
    assert field_reference("is_primary") is None


def test_registry_ontologies_are_vendored():
    for ref in FIELD_REFERENCES.values():
        for name in ref.ontologies:
            assert name in ONTOLOGY_NAMES, (ref.field, name)


def test_schema_fields_have_registry_or_are_is_primary_or_identifiers():
    for key, _label, _canonical in SCHEMA_FIELDS:
        if key == "is_primary" or key in IDENTIFIER_FIELDS:
            continue
        assert field_reference(key) is not None, key


def test_cancer_type_placeholders():
    assert field_reference("cancer_type").placeholders == ("unknown", "na")
