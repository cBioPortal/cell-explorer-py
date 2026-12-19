"""Donor and sample ID fields: schema fields, free-text identifiers, never mapped to terms."""

from cell_explorer_api.services.fields import (
    ColumnFacts, FieldDef, load_fields, resolve_bindings,
)
from cell_explorer_api.services.value_map.view import mapped_fields

FIELDS = (
    FieldDef("donor_id", "Donor ID", "schema", "donor_id", (), None, False),
    FieldDef("sample_id", "Sample ID", "schema", "sample_id", (), None, False),
    FieldDef("is_primary", "Is primary data", "schema", "is_primary_data", (), None, False),
    FieldDef("tissue", "Tissue", "schema", "tissue", (), 10, True),
)


async def test_identifier_fields_are_schema_fields(filter_db):
    by_key = {f.key: f for f in await load_fields(filter_db)}
    for key in ("donor_id", "sample_id"):
        assert by_key[key].kind == "schema"
    assert by_key["donor_id"].label == "Donor ID"
    assert by_key["sample_id"].canonical == "sample_id"


def test_donor_id_auto_binds_to_its_column():
    resolved = resolve_bindings(
        [ColumnFacts("donor_id", "categorical", 3, ("D1", "D2", "D3"))], {}, FIELDS)
    assert resolved["donor_id"].column == "donor_id"


def test_is_primary_never_auto_binds():
    cols = [ColumnFacts("is_primary_data", "categorical", 2, ("True", "False"))]
    assert resolve_bindings(cols, {}, FIELDS)["is_primary"].column is None
    explicit = resolve_bindings(cols, {"is_primary": ("is_primary_data", None)}, FIELDS)
    assert explicit["is_primary"].column == "is_primary_data"
    assert explicit["is_primary"].state == "column"


def test_identifier_fields_not_mapped():
    cols = [ColumnFacts("donor_id", "categorical", 2, ("D1", "D2")),
            ColumnFacts("sample_id", "categorical", 2, ("S1", "S2")),
            ColumnFacts("tissue", "categorical", 1, ("lung",))]
    resolved = resolve_bindings(cols, {"sample_id": ("sample_id", None)}, FIELDS)
    assert resolved["donor_id"].column == "donor_id"
    assert resolved["sample_id"].column == "sample_id"
    assert [f.key for f in mapped_fields(resolved, FIELDS)] == ["tissue"]
