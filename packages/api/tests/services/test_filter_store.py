from cell_explorer_api.db.models import Field, Filter
from cell_explorer_api.services.facets import FacetDefinition, load_filters

SEEDED = (
    FacetDefinition("tissue", "Tissue", 10, "tissue", ("organ", "tissue_site"), True),
    FacetDefinition("cell_type", "Cell type", 20, "cell_type", ("celltype", "author_cell_type"), True),
    FacetDefinition("disease", "Disease", 30, "disease", ("condition",), True),
    FacetDefinition("assay", "Assay", 40, "assay", (), True),
)


async def test_seed_loads_the_four_filters(filter_db):
    assert await load_filters(filter_db, enabled_only=True) == SEEDED


async def test_disabled_filter_hidden_when_enabled_only(filter_db):
    row = await filter_db.get(Filter, "disease")
    row.enabled = False
    filter_db.add(row)
    await filter_db.commit()

    enabled = await load_filters(filter_db, enabled_only=True)
    assert [d.key for d in enabled] == ["tissue", "cell_type", "assay"]

    everything = await load_filters(filter_db, enabled_only=False)
    assert [d.key for d in everything] == ["tissue", "cell_type", "disease", "assay"]
    assert [d.enabled for d in everything] == [True, True, False, True]


async def test_order_then_key(filter_db):
    filter_db.add(Field(key="zeta", label="Z", kind="custom", canonical="zeta"))
    filter_db.add(Field(key="alpha", label="A", kind="custom", canonical="alpha"))
    await filter_db.flush()
    filter_db.add(Filter(key="zeta", order=5))
    filter_db.add(Filter(key="alpha", order=10))
    await filter_db.commit()
    keys = [d.key for d in await load_filters(filter_db, enabled_only=False)]
    assert keys == ["zeta", "alpha", "tissue", "cell_type", "disease", "assay"]
