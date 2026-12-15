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
)
from cell_explorer_api.services.fields import load_bindings, load_fields, resolve_for_dataset
from factories import make_dataset, seed_reference_releases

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
    item = next(i for i in c.missing["described"] if i.text == "Assay: not bound")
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
                             path="other.zarr", is_active=False)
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
