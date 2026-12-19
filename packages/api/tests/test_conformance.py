"""Conformance level per dataset store: service rules and the admin route."""

import uuid

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlmodel import SQLModel, select
from sqlmodel.ext.asyncio.session import AsyncSession

from cell_explorer_api.config import Settings
from cell_explorer_api.db import create_engine
from cell_explorer_api.db.models import (
    DatasetStore,
    DatasetStoreMetadata,
    DatasetValueMap,
    Datasource,
    DatasourceType,
    OntologyTerm,
    ReferenceRelease,
    utcnow,
)
from cell_explorer_api.main import create_app
from cell_explorer_api.services.conformance import (
    CORE_FIELDS,
    SCHEMA_VERSION,
    Conformance,
    conformance,
    conformance_many,
    load_active_stores,
)
from cell_explorer_api.services.fields import (
    load_all_bindings,
    load_bindings,
    load_fields,
    resolve_for_dataset,
)
from cell_explorer_api.services.value_map.view import build_value_map
from factories import count_queries, make_dataset, seed_reference_releases

pytestmark = pytest.mark.asyncio(loop_scope="session")

API_KEY = "test-admin-key"
AUTH_HEADER = {"Authorization": f"Bearer {API_KEY}"}
LABELS = {"cell_type": "Cell type", "tissue": "Tissue", "disease": "Disease",
          "assay": "Assay", "organism": "Organism"}
VALUES = {"cell_type": ["T"], "tissue": ["lung"], "disease": ["normal"],
          "assay": ["10x"], "organism": ["human"]}
TARGETS = {"cell_type": "CL:0000084", "tissue": "UBERON:0002048", "disease": "PATO:0000461",
           "assay": "EFO:0009922", "organism": "NCBITaxon:9606"}
GOOD_DESCRIPTORS = {"x_value_type": "log1p", "gene_symbol_column": "gene_name",
                    "gene_id_type": "symbol", "gene_reference": "unknown"}


def _facets(skip=()):
    return {k: {"dtype": "categorical", "cardinality": len(v), "values": v}
            for k, v in VALUES.items() if k not in skip}


def _metadata(skip=(), **over):
    base = dict(
        n_obs=100, n_vars=50, x_encoding="array", obsm_keys=["X_umap"], obsm_ncols={"X_umap": 2},
        obs_columns=list(VALUES), obs_facets=_facets(skip),
        value_facts={k: {"values": v, "counts": {x: 10 for x in v}} for k, v in VALUES.items()},
        descriptors=GOOD_DESCRIPTORS, fetched_at=utcnow(), status="ok",
    )
    base.update(over)
    return base


@pytest_asyncio.fixture(loop_scope="session")
async def engine():
    engine = create_engine("sqlite+aiosqlite://")
    async with engine.begin() as conn:
        await conn.run_sync(SQLModel.metadata.create_all)
    yield engine
    await engine.dispose()


@pytest_asyncio.fixture(loop_scope="session")
async def seeded(engine, seed_filters):
    async with AsyncSession(engine, expire_on_commit=False) as s:
        s.add(Datasource(name="Fx", type=DatasourceType.S3_CLOUDFRONT, base_url="http://x"))
        seed_filters(s)
        await seed_reference_releases(s)
        await s.commit()
    return engine


async def _make(engine, slug, *, metadata="default", bindings="all", skip=(), overrides=None,
                confirm=(), suggest=(), deprecate=(), older=()):
    """A dataset + active store (+ metadata, bindings, map entries); returns (slug, store_id)."""
    async with AsyncSession(engine, expire_on_commit=False) as s:
        ds = (await s.exec(select(Datasource))).first()
        bound = {k: (k, None) for k in VALUES if k not in skip} if bindings == "all" else bindings
        md = _metadata(skip) if metadata == "default" else metadata
        d = await make_dataset(s, datasource=ds, slug=slug, metadata=md, bindings=bound)
        store = (await s.exec(select(DatasetStore).where(DatasetStore.dataset_id == d.id))).one()
        if overrides:
            store.descriptor_overrides = overrides
            s.add(store)
        releases = {r.name: r for r in (await s.exec(select(ReferenceRelease))).all()
                    if r.kind == "ontology"}
        for key in dict.fromkeys((*confirm, *suggest, *deprecate, *older)):
            fld_release = {"cell_type": "CL", "tissue": "UBERON", "disease": "PATO",
                           "assay": "EFO"}.get(key)
            rel = releases[fld_release] if fld_release else None
            if key in older:
                old = ReferenceRelease(kind="ontology", name=rel.name, organism=rel.organism,
                                       version="old", active=False)
                s.add(old)
                await s.flush()
                rel = old
            if key in deprecate:
                s.add(OntologyTerm(release_id=rel.id, term_id=TARGETS[key], label="x",
                                   deprecated=True))
            s.add(DatasetValueMap(
                dataset_id=d.id, field_key=key, source_value=VALUES[key][0], target=TARGETS[key],
                status="suggested" if key in suggest else "confirmed",
                release_id=rel.id if rel else None, updated_by="t"))
        await s.commit()
        return slug, store.id


async def _run(engine, slug):
    async with AsyncSession(engine, expire_on_commit=False) as s:
        from cell_explorer_api.db.models import Dataset
        d = (await s.exec(select(Dataset).where(Dataset.slug == slug))).one()
        store = (await s.exec(select(DatasetStore).where(DatasetStore.dataset_id == d.id))).one()
        md = await s.get(DatasetStoreMetadata, store.id)
        return await conformance(s, d, store, md, await load_fields(s), await load_bindings(s, d.id))


def _texts(items):
    return [i.text for i in items]


async def test_constants():
    assert CORE_FIELDS == ("cell_type", "tissue", "disease", "assay", "organism")
    assert SCHEMA_VERSION == "1.0.0"


async def test_not_explorable(seeded):
    slug, _ = await _make(seeded, "c-none", metadata=None)
    c = await _run(seeded, slug)
    assert isinstance(c, Conformance)
    assert c.level == "not_explorable"
    assert _texts(c.missing["explorable"]) == ["not harvested"]
    assert c.missing["explorable"][0].tab == "stores"
    assert set(c.missing) == {"explorable", "described", "harmonised"}


async def test_failed_harvest_not_explorable(seeded):
    slug, _ = await _make(seeded, "c-failed", metadata=_metadata(status="error"))
    c = await _run(seeded, slug)
    assert c.level == "not_explorable"
    assert _texts(c.missing["explorable"]) == ["last harvest failed"]


async def test_explorable_missing_core_binding(seeded):
    slug, _ = await _make(seeded, "c-assay", skip=("assay",))
    c = await _run(seeded, slug)
    assert c.level == "explorable"
    assert c.missing["explorable"] == []
    item = next(i for i in c.missing["described"] if i.text == "Assay: no column assigned")
    assert (item.tab, item.field) == ("fields", "assay")


async def test_gene_symbols_from_ensembl_index_missing(seeded):
    d = {**GOOD_DESCRIPTORS, "gene_symbol_column": None, "gene_id_type": "ensembl"}
    slug, _ = await _make(seeded, "c-ens", metadata=_metadata(descriptors=d))
    c = await _run(seeded, slug)
    assert c.level == "explorable"
    item = next(i for i in c.missing["described"] if i.text == "Gene symbols unknown")
    assert item.tab == "overview"


async def test_gene_symbols_unknown_type_missing(seeded):
    d = {**GOOD_DESCRIPTORS, "gene_symbol_column": None, "gene_id_type": "unknown"}
    slug, _ = await _make(seeded, "c-unk", metadata=_metadata(descriptors=d))
    c = await _run(seeded, slug)
    assert c.level == "explorable"
    assert "Gene symbols unknown" in _texts(c.missing["described"])


async def test_gene_symbols_symbol_index_known(seeded):
    d = {**GOOD_DESCRIPTORS, "gene_symbol_column": None, "gene_id_type": "symbol"}
    slug, _ = await _make(seeded, "c-sym", metadata=_metadata(descriptors=d))
    c = await _run(seeded, slug)
    assert "Gene symbols unknown" not in _texts(c.missing["described"])
    assert c.level == "described"


async def test_gene_symbols_explicit_var_index(seeded):
    d = {**GOOD_DESCRIPTORS, "gene_symbol_column": None, "gene_id_type": "ensembl"}
    slug, _ = await _make(seeded, "c-idx", metadata=_metadata(descriptors=d),
                          overrides={"gene_symbol_column": None})
    c = await _run(seeded, slug)
    assert "Gene symbols unknown" not in _texts(c.missing["described"])
    assert c.level == "described"


async def test_descriptors_not_recorded(seeded):
    slug, _ = await _make(seeded, "c-nodesc", metadata=_metadata(descriptors=None))
    c = await _run(seeded, slug)
    assert c.level == "explorable"
    assert "Refresh metadata to record descriptors" in _texts(c.missing["described"])


async def test_described_with_unconfirmed(seeded):
    slug, _ = await _make(seeded, "c-unconf", confirm=("tissue", "disease", "assay", "organism"),
                          suggest=("cell_type",))
    c = await _run(seeded, slug)
    assert c.level == "described"
    assert c.missing["described"] == []
    assert _texts(c.missing["harmonised"]) == ["Cell type: 1 value not confirmed"]
    item = c.missing["harmonised"][0]
    assert (item.tab, item.field) == ("ontology", "cell_type")


async def test_harmonised(seeded):
    slug, _ = await _make(seeded, "c-ok", confirm=tuple(VALUES))
    c = await _run(seeded, slug)
    assert c.level == "harmonised"
    assert c.missing == {"explorable": [], "described": [], "harmonised": []}


async def test_identifier_fields_do_not_change_level(seeded):
    md = _metadata()
    md["obs_columns"] = [*md["obs_columns"], "donor_id"]
    md["obs_facets"] = {**md["obs_facets"],
                        "donor_id": {"dtype": "categorical", "cardinality": 2, "values": ["D1", "D2"]}}
    bound = {**{k: (k, None) for k in VALUES}, "donor_id": ("donor_id", None)}
    slug, _ = await _make(seeded, "donor-bound", metadata=md, bindings=bound,
                          confirm=tuple(VALUES))
    c = await _run(seeded, slug)
    assert c.level == "harmonised"


async def test_deprecated_blocks_harmonised(seeded):
    slug, _ = await _make(seeded, "c-dep", confirm=tuple(VALUES), deprecate=("cell_type",))
    c = await _run(seeded, slug)
    assert c.level == "described"
    assert _texts(c.missing["harmonised"]) == ["Cell type: 1 value uses deprecated terms"]


async def test_older_release_counts(seeded):
    slug, _ = await _make(seeded, "c-old", confirm=tuple(VALUES), older=("tissue",))
    c = await _run(seeded, slug)
    assert c.level == "harmonised"
    from cell_explorer_api.db.models import Dataset
    from cell_explorer_api.services.value_map.view import build_value_map
    async with AsyncSession(seeded, expire_on_commit=False) as s:
        d = (await s.exec(select(Dataset).where(Dataset.slug == slug))).one()
        store = (await s.exec(select(DatasetStore).where(DatasetStore.dataset_id == d.id))).one()
        md = await s.get(DatasetStoreMetadata, store.id)
        fields = await load_fields(s)
        res = resolve_for_dataset(md, await load_bindings(s, d.id), fields)
        fm = next(f for f in (await build_value_map(s, d.id, md, res, fields)).fields
                  if f.field == "tissue")
    assert fm.values[0].entry.flag == "older_release"


async def test_plural_copy(seeded):
    vals = {**VALUES, "cell_type": ["T", "B", "NK"]}
    md = _metadata(
        obs_facets={**_facets(), "cell_type": {"dtype": "categorical", "cardinality": 3,
                                                "values": vals["cell_type"]}},
        value_facts={k: {"values": v, "counts": {x: 10 for x in v}} for k, v in vals.items()})
    slug, _ = await _make(seeded, "c-plural", metadata=md)
    c = await _run(seeded, slug)
    assert "Cell type: 3 values not confirmed" in _texts(c.missing["harmonised"])


async def test_unrecorded_column(seeded):
    md = _metadata()
    md["value_facts"] = {k: v for k, v in md["value_facts"].items() if k != "assay"}
    slug, _ = await _make(seeded, "c-unrec", metadata=md,
                          confirm=("cell_type", "tissue", "disease", "organism"))
    c = await _run(seeded, slug)
    assert c.level == "described"
    assert _texts(c.missing["harmonised"]) == ["Assay: refresh metadata to record values"]


async def _parity_fixtures(engine):
    """One dataset per case; returns {slug: expected level}."""
    expected = {}

    async def add(slug, level, **kw):
        await _make(engine, slug, **kw)
        expected[slug] = level

    await add("p-none", "not_explorable", metadata=None)
    await add("p-failed", "not_explorable", metadata=_metadata(status="error"))
    await add("p-assay", "explorable", skip=("assay",))
    await add("p-nodesc", "explorable", metadata=_metadata(descriptors=None))
    await add("p-unconf", "described", confirm=("tissue", "disease", "assay", "organism"),
              suggest=("cell_type",))
    await add("p-ok", "harmonised", confirm=tuple(VALUES))
    await add("p-dep", "described", confirm=tuple(VALUES))
    # A suggested entry on a deprecated term: flagged, but only "not confirmed" blocks.
    await add("p-dep-sugg", "described", confirm=("cell_type", "tissue", "assay", "organism"),
              suggest=("disease",))
    await add("p-old", "harmonised", confirm=tuple(VALUES), older=("tissue",))
    unrec = _metadata()
    unrec["value_facts"] = {k: v for k, v in unrec["value_facts"].items() if k != "assay"}
    await add("p-unrec", "described", metadata=unrec, confirm=tuple(VALUES))
    # Organism as a constant, a non-core schema field (sex), and orphaned entries.
    md = _metadata()
    md["obs_columns"] = [*md["obs_columns"], "sex"]
    md["obs_facets"]["sex"] = {"dtype": "categorical", "cardinality": 2, "values": ["F", "M"]}
    md["value_facts"]["sex"] = {"values": ["F", "M"], "counts": {"F": 4, "M": 6}}
    bindings = {k: (k, None) for k in VALUES if k != "organism"}
    bindings |= {"organism": (None, "human"), "sex": ("sex", None)}
    await add("p-mixed", "harmonised", metadata=md, bindings=bindings, confirm=tuple(VALUES))
    async with AsyncSession(engine, expire_on_commit=False) as s:
        from cell_explorer_api.db.models import Dataset
        # Deprecated terms of their own, so no other case's (shared) targets are deprecated.
        for slug, field, target in (("p-dep", "cell_type", "CL:9999991"),
                                    ("p-dep-sugg", "disease", "PATO:9999992")):
            d = (await s.exec(select(Dataset).where(Dataset.slug == slug))).one()
            e = (await s.exec(select(DatasetValueMap).where(
                DatasetValueMap.dataset_id == d.id, DatasetValueMap.field_key == field))).one()
            e.target = target
            s.add(e)
            s.add(OntologyTerm(release_id=e.release_id, term_id=target, label="x", deprecated=True))
        for slug, field, value, status in (
            ("p-mixed", "sex", "F", "confirmed"), ("p-mixed", "cell_type", "gone", "confirmed"),
            ("p-unrec", "assay", "gone", "suggested"), ("p-unconf", "tissue", "gone", "suggested"),
        ):
            d = (await s.exec(select(Dataset).where(Dataset.slug == slug))).one()
            s.add(DatasetValueMap(dataset_id=d.id, field_key=field, source_value=value,
                                  target="PATO:0000383", status=status, updated_by="t"))
        await s.commit()
    return expected


async def test_batch_matches_per_dataset(seeded):
    """conformance_many over every case at once = conformance() per store = build_value_map counts."""
    expected = await _parity_fixtures(seeded)
    async with AsyncSession(seeded, expire_on_commit=False) as s:
        from cell_explorer_api.db.models import Dataset
        datasets = {d.id: d for d in (await s.exec(select(Dataset))).all()}
        stores = await load_active_stores(s, list(datasets))
        fields = await load_fields(s)
        bindings = await load_all_bindings(s, list(datasets))
        batch = await conformance_many(s, list(stores.values()), fields, bindings)
        assert set(batch) == set(datasets)
        for dataset_id, (store, md) in stores.items():
            slug = datasets[dataset_id].slug
            got = batch[dataset_id]
            assert got.conformance.level == expected[slug], (slug, got.conformance.missing)
            one = await conformance(s, datasets[dataset_id], store, md, fields, bindings[dataset_id])
            assert got.conformance == one, slug
            resolved = resolve_for_dataset(md, bindings[dataset_id], fields)
            facts = (md.value_facts if md is not None else None) or {}
            vmap = (await build_value_map(s, dataset_id, md, resolved, fields)).fields
            assert list(got.fields) == [m.field for m in vmap], slug
            for m in vmap:
                recorded = m.constant is not None or m.column in facts
                c = got.fields[m.field]
                assert (c.total, c.mapped, c.suggested, c.unmapped, c.flagged, c.orphaned) == (
                    len(m.values) if recorded else None, m.counts.mapped, m.counts.suggested,
                    m.counts.unmapped, m.counts.flagged, len(m.orphaned)), (slug, m.field)
    by_slug = {datasets[i].slug: batch[i] for i in batch}
    assert by_slug["p-mixed"].fields["cell_type"].orphaned == 1
    assert by_slug["p-mixed"].fields["sex"].mapped == 1
    assert by_slug["p-unrec"].fields["assay"].total is None
    assert by_slug["p-dep"].fields["cell_type"].flagged == 1
    assert by_slug["p-dep-sugg"].fields["disease"].flagged == 1
    assert by_slug["p-old"].fields["tissue"].flagged == 1


async def test_batch_query_count_is_fixed(seeded):
    """The batch issues the same number of statements for 2 datasets as for 8."""
    async def run():
        async with AsyncSession(seeded, expire_on_commit=False) as s:
            from cell_explorer_api.db.models import Dataset
            ids = [d.id for d in (await s.exec(select(Dataset))).all()]
            stores = await load_active_stores(s, ids)
            fields = await load_fields(s)
            bindings = await load_all_bindings(s, ids)
            with count_queries(seeded) as counter:
                out = await conformance_many(s, list(stores.values()), fields, bindings)
            return len(out), counter["n"]

    for i in range(2):
        await _make(seeded, f"q-{i}", confirm=tuple(VALUES), deprecate=("cell_type",) if i == 0 else ())
    few = await run()
    for i in range(2, 8):
        await _make(seeded, f"q-{i}", confirm=("cell_type", "organism"), suggest=("tissue",),
                    older=("assay",) if i == 2 else ())
    many = await run()
    assert (few[0], many[0]) == (2, 8)
    assert many[1] == few[1] <= 3


@pytest_asyncio.fixture(loop_scope="session")
async def client(seeded):
    app = create_app(Settings(database_url="sqlite+aiosqlite://", admin_api_key=API_KEY))
    app.state.db_engine = seeded
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test",
                           headers=AUTH_HEADER) as c:
        c.engine = seeded
        yield c


async def test_route_default_store(seeded, client):
    slug, _ = await _make(seeded, "r-default", confirm=tuple(VALUES))
    res = await client.get(f"/api/admin/datasets/{slug}/conformance")
    assert res.status_code == 200, res.text
    assert res.json()["level"] == "harmonised"
    assert res.json()["schema_version"] == "1.0.0"


async def test_route_selected_store(seeded, client):
    slug, _ = await _make(seeded, "r-sel", confirm=tuple(VALUES))
    async with AsyncSession(seeded, expire_on_commit=False) as s:
        from cell_explorer_api.db.models import Dataset
        d = (await s.exec(select(Dataset).where(Dataset.slug == slug))).one()
        active = (await s.exec(select(DatasetStore).where(DatasetStore.dataset_id == d.id))).one()
        other = DatasetStore(dataset_id=d.id, datasource_id=active.datasource_id,
                             path="other.zarr", version=2, is_active=False)
        s.add(other)
        await s.flush()
        s.add(DatasetStoreMetadata(store_id=other.id, **_metadata(n_obs=0)))
        await s.commit()
    res = await client.get(f"/api/admin/datasets/{slug}/conformance", params={"store": str(other.id)})
    assert res.status_code == 200, res.text
    assert res.json()["level"] == "not_explorable"
    res = await client.get(f"/api/admin/datasets/{slug}/conformance")
    assert res.json()["level"] == "harmonised"


async def test_route_foreign_store_404(seeded, client):
    slug, _ = await _make(seeded, "r-own")
    _, foreign = await _make(seeded, "r-foreign")
    res = await client.get(f"/api/admin/datasets/{slug}/conformance", params={"store": str(foreign)})
    assert res.status_code == 404
    res = await client.get(f"/api/admin/datasets/{slug}/conformance",
                           params={"store": str(uuid.uuid4())})
    assert res.status_code == 404


async def test_conformance_uses_the_store_links(seeded, client):
    """A draft whose file names assay `assay_name` is harmonised through its own link."""
    from cell_explorer_api.db.models import Dataset, DatasetFieldBinding
    from cell_explorer_api.services.dataset_stores import add_store

    slug, live = await _make(seeded, "r-links", confirm=tuple(VALUES))
    async with AsyncSession(seeded, expire_on_commit=False) as s:
        d = (await s.exec(select(Dataset).where(Dataset.slug == slug))).one()
        draft = await add_store(s, d, datasource_id=d.datasource_id, path="draft.zarr")
        md = _metadata(skip=("assay",))
        md["obs_facets"]["assay_name"] = _facets()["assay"]
        md["value_facts"]["assay_name"] = md["value_facts"].pop("assay")
        s.add(DatasetStoreMetadata(store_id=draft.id, **md))
        row = (await s.exec(select(DatasetFieldBinding).where(
            DatasetFieldBinding.store_id == draft.id,
            DatasetFieldBinding.field_key == "assay"))).one()
        row.source_column = "assay_name"
        s.add(row)
        await s.commit()
    res = await client.get(f"/api/admin/datasets/{slug}/conformance", params={"store": str(draft.id)})
    assert res.status_code == 200, res.text
    assert res.json()["level"] == "harmonised", res.json()["missing"]
    res = await client.get(f"/api/admin/datasets/{slug}/conformance")
    assert res.json()["level"] == "harmonised"
