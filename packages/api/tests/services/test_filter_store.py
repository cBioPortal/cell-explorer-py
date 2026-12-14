from cell_explorer_api.db.models import Field, Filter
from cell_explorer_api.services.fields import FieldDef, load_fields

SEEDED = (
    FieldDef("tissue", "Tissue", "schema", "tissue", ("organ", "tissue_site"), 10, True),
    FieldDef("cell_type", "Cell type", "schema", "cell_type", ("celltype", "author_cell_type"), 20, True),
    FieldDef("disease", "Disease", "schema", "disease", ("condition",), 30, True),
    FieldDef("assay", "Assay", "schema", "assay", (), 40, True),
)


def _filters(fields):
    return [f for f in fields if f.filter_order is not None]


async def test_seed_loads_the_four_filters(filter_db):
    assert tuple(_filters(await load_fields(filter_db))) == SEEDED


async def test_disabled_filter_is_loaded_turned_off(filter_db):
    row = await filter_db.get(Filter, "disease")
    row.enabled = False
    filter_db.add(row)
    await filter_db.commit()

    filters = _filters(await load_fields(filter_db))
    assert [d.key for d in filters if d.filter_enabled] == ["tissue", "cell_type", "assay"]
    assert [d.key for d in filters] == ["tissue", "cell_type", "disease", "assay"]
    assert [d.filter_enabled for d in filters] == [True, True, False, True]


async def test_order_then_key(filter_db):
    filter_db.add(Field(key="zeta", label="Z", kind="custom", canonical="zeta"))
    filter_db.add(Field(key="alpha", label="A", kind="custom", canonical="alpha"))
    await filter_db.flush()
    filter_db.add(Filter(key="zeta", order=5))
    filter_db.add(Filter(key="alpha", order=10))
    await filter_db.commit()
    keys = [d.key for d in _filters(await load_fields(filter_db))]
    assert keys == ["zeta", "alpha", "tissue", "cell_type", "disease", "assay"]
