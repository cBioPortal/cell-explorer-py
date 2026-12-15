"""Admin term search across datasets: service rules and the route."""

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlmodel import SQLModel, select
from sqlmodel.ext.asyncio.session import AsyncSession

from cell_explorer_api.config import Settings
from cell_explorer_api.db import create_engine
from cell_explorer_api.db.models import (
    Collection,
    Dataset,
    DatasetLineage,
    DatasetStore,
    DatasetValueMap,
    Datasource,
    DatasourceType,
    OntologyTerm,
    ReferenceRelease,
    TermAncestor,
    utcnow,
)
from cell_explorer_api.main import create_app
from cell_explorer_api.services.term_search import TermSearchResult, search_datasets
from factories import count_queries, make_dataset, seed_reference_releases

pytestmark = pytest.mark.asyncio(loop_scope="session")

API_KEY = "test-admin-key"
AUTH_HEADER = {"Authorization": f"Bearer {API_KEY}"}
T_CELL, CD8_T, B_CELL = "CL:0000084", "CL:0000625", "CL:0000236"
LUNG = "UBERON:0002048"
HUMAN, MOUSE = "NCBITaxon:9606", "NCBITaxon:10090"
RELEASE_OF = {"cell_type": "CL", "tissue": "UBERON", "disease": "MONDO", "assay": "EFO"}


def _metadata(columns, n_obs=1000, recorded=None):
    """Explorable metadata; `columns` = {column: {value: cells}}. `recorded` limits value_facts."""
    recorded = columns if recorded is None else recorded
    return dict(
        n_obs=n_obs, n_vars=50, x_encoding="array", obsm_keys=["X_umap"],
        obsm_ncols={"X_umap": 2}, obs_columns=list(columns),
        obs_facets={c: {"dtype": "categorical", "cardinality": len(v), "values": list(v)}
                    for c, v in columns.items()},
        value_facts={c: {"values": list(v), "counts": dict(v)} for c, v in recorded.items()},
        fetched_at=utcnow(), status="ok",
    )


@pytest_asyncio.fixture(loop_scope="session")
async def engine(seed_filters):
    engine = create_engine("sqlite+aiosqlite://")
    async with engine.begin() as conn:
        await conn.run_sync(SQLModel.metadata.create_all)
    async with AsyncSession(engine, expire_on_commit=False) as s:
        s.add(Datasource(name="Fx", type=DatasourceType.S3_CLOUDFRONT, base_url="http://x"))
        seed_filters(s)
        await seed_reference_releases(s)
        await s.commit()
    yield engine
    await engine.dispose()


async def _release(s, name, *, older=False):
    rel = (await s.exec(select(ReferenceRelease).where(
        ReferenceRelease.kind == "ontology", ReferenceRelease.name == name,
        ReferenceRelease.active == True))).one()  # noqa: E712
    if not older:
        return rel
    old = ReferenceRelease(kind="ontology", name=name, organism=rel.organism, version="old",
                           active=False)
    s.add(old)
    await s.flush()
    return old


async def _make(engine, slug, *, columns=None, metadata="default", bindings=None, entries=(),
                active=True, **fields):
    """A dataset with an active store; `entries` = (field, value, target[, status[, release]]).

    `release` is "older" for an inactive release of the field's ontology. Returns the dataset.
    """
    columns = columns or {}
    async with AsyncSession(engine, expire_on_commit=False) as s:
        ds = (await s.exec(select(Datasource))).first()
        md = _metadata(columns) if metadata == "default" else metadata
        bound = bindings if bindings is not None else {c: (c, None) for c in columns}
        d = await make_dataset(s, datasource=ds, slug=slug, metadata=md, bindings=bound, **fields)
        if not active:
            store = (await s.exec(select(DatasetStore).where(DatasetStore.dataset_id == d.id))).one()
            store.is_active = False
            s.add(store)
        for field, value, target, *rest in entries:
            status = rest[0] if rest else "confirmed"
            rel = None
            if field in RELEASE_OF:
                rel = await _release(s, RELEASE_OF[field], older=len(rest) > 1 and rest[1] == "older")
            s.add(DatasetValueMap(dataset_id=d.id, field_key=field, source_value=value,
                                  target=target, status=status,
                                  release_id=rel.id if rel else None, updated_by="t"))
        await s.commit()
        return d


async def _link(engine, term, ancestor, *, release_id=None):
    async with AsyncSession(engine, expire_on_commit=False) as s:
        rid = release_id or (await _release(s, "CL")).id
        s.add(TermAncestor(release_id=rid, term_id=term, ancestor_id=ancestor))
        await s.commit()


async def _search(engine, terms, include_suggested=False) -> TermSearchResult:
    async with AsyncSession(engine, expire_on_commit=False) as s:
        return await search_datasets(s, terms, include_suggested)


def _by_slug(result):
    return {d.slug: d for d in result.datasets}


async def test_exact_term_match(engine):
    async with AsyncSession(engine, expire_on_commit=False) as s:
        s.add(OntologyTerm(release_id=(await _release(s, "CL")).id, term_id=T_CELL, label="T cell"))
        col = Collection(name="Atlas", slug="atlas")
        s.add(col)
        await s.commit()
    await _make(engine, "exact", name="Exact", collection_id=col.id, is_public=True,
                columns={"cell_type": {"T cells": 120, "B cells": 30}},
                entries=[("cell_type", "T cells", T_CELL), ("cell_type", "B cells", B_CELL)])
    r = await _search(engine, [T_CELL])
    assert [t.model_dump() for t in r.terms] == [{"term_id": T_CELL, "label": "T cell"}]
    [d] = r.datasets
    assert (d.slug, d.name, d.collection, d.is_public) == ("exact", "Exact", "Atlas", True)
    assert d.primary_status == "primary" and d.derived_from == []
    assert d.level == "explorable"
    assert d.per_term[T_CELL].model_dump() == {"cells": 120, "values": ["T cells"],
                                                "suggested": False}


async def test_descendant_match(engine):
    await _link(engine, CD8_T, T_CELL)
    await _make(engine, "desc", columns={"cell_type": {"T cells": 120, "CD8": 40, "B": 5}},
                entries=[("cell_type", "T cells", T_CELL), ("cell_type", "CD8", CD8_T),
                         ("cell_type", "B", B_CELL)])
    hit = _by_slug(await _search(engine, [T_CELL]))["desc"].per_term[T_CELL]
    assert hit.cells == 160
    assert hit.values == ["CD8", "T cells"]
    # The descendant itself matches only its own values.
    assert _by_slug(await _search(engine, [CD8_T]))["desc"].per_term[CD8_T].cells == 40


async def test_suggested_excluded_by_default(engine):
    await _make(engine, "sugg", columns={"cell_type": {"T cells": 120}},
                entries=[("cell_type", "T cells", T_CELL, "suggested")])
    assert (await _search(engine, [T_CELL])).datasets == []


async def test_include_suggested(engine):
    await _make(engine, "sugg", columns={"cell_type": {"T cells": 120, "CD8": 40}},
                entries=[("cell_type", "T cells", T_CELL),
                         ("cell_type", "CD8", T_CELL, "suggested")])
    hit = (await _search(engine, [T_CELL], include_suggested=True)).datasets[0].per_term[T_CELL]
    assert (hit.cells, hit.values, hit.suggested) == (160, ["CD8", "T cells"], True)
    hit = (await _search(engine, [T_CELL])).datasets[0].per_term[T_CELL]
    assert (hit.cells, hit.suggested) == (120, False)


async def test_placeholder_never_matches(engine):
    await _make(engine, "ph", columns={"cell_type": {"?": 7}, "tissue": {"lung": 7}},
                entries=[("cell_type", "?", "unknown"), ("tissue", "lung", LUNG)])
    assert (await _search(engine, ["unknown"])).datasets == []
    assert (await _search(engine, ["unknown", LUNG])).datasets == []


async def test_and_across_terms(engine):
    await _make(engine, "both", columns={"cell_type": {"T": 10}, "tissue": {"lung": 10}},
                entries=[("cell_type", "T", T_CELL), ("tissue", "lung", LUNG)])
    await _make(engine, "one", columns={"cell_type": {"T": 10}}, entries=[("cell_type", "T", T_CELL)])
    r = await _search(engine, [T_CELL, LUNG])
    assert [d.slug for d in r.datasets] == ["both"]
    assert set(r.datasets[0].per_term) == {T_CELL, LUNG}
    assert [t.term_id for t in r.terms] == [T_CELL, LUNG]


async def test_constant_counts_n_obs(engine):
    await _make(engine, "const", metadata=_metadata({"cell_type": {"T": 3}}, n_obs=500),
                bindings={"cell_type": ("cell_type", None), "tissue": (None, "lung")},
                entries=[("tissue", "lung", LUNG)])
    assert (await _search(engine, [LUNG])).datasets[0].per_term[LUNG].cells == 500


async def test_organism_exact(engine):
    await _make(engine, "org", metadata=_metadata({}, n_obs=250),
                bindings={"organism": (None, "human")},
                entries=[("organism", "human", HUMAN)])
    r = await _search(engine, [HUMAN])
    assert r.terms[0].label == "Homo sapiens"
    assert r.datasets[0].per_term[HUMAN].model_dump() == {
        "cells": 250, "values": ["human"], "suggested": False}
    assert (await _search(engine, [MOUSE])).datasets == []


async def test_older_release_entry_still_matches(engine):
    d = await _make(engine, "older", columns={"cell_type": {"CD8": 40}},
                    entries=[("cell_type", "CD8", CD8_T, "confirmed", "older")])
    async with AsyncSession(engine, expire_on_commit=False) as s:
        entry = (await s.exec(select(DatasetValueMap).where(DatasetValueMap.dataset_id == d.id))).one()
    await _link(engine, CD8_T, T_CELL, release_id=entry.release_id)  # active release: no link
    hit = (await _search(engine, [T_CELL])).datasets[0].per_term[T_CELL]
    assert hit.cells == 40


async def test_link_from_other_release_ignored(engine):
    await _link(engine, CD8_T, T_CELL)  # active release only
    await _make(engine, "other-rel", columns={"cell_type": {"CD8": 40}},
                entries=[("cell_type", "CD8", CD8_T, "confirmed", "older")])
    assert (await _search(engine, [T_CELL])).datasets == []


async def test_unknown_term_empty(engine):
    await _make(engine, "u", columns={"cell_type": {"T": 1}}, entries=[("cell_type", "T", T_CELL)])
    r = await _search(engine, ["CL:9999999"])
    assert r.datasets == []
    assert [t.model_dump() for t in r.terms] == [{"term_id": "CL:9999999", "label": None}]


async def test_skips_unharvested_and_storeless(engine):
    await _make(engine, "no-md", metadata=None, bindings={"cell_type": ("cell_type", None)},
                entries=[("cell_type", "T", T_CELL)])
    await _make(engine, "no-store", columns={"cell_type": {"T": 5}}, active=False,
                entries=[("cell_type", "T", T_CELL)])
    await _make(engine, "ok", columns={"cell_type": {"T": 5}}, entries=[("cell_type", "T", T_CELL)])
    assert [d.slug for d in (await _search(engine, [T_CELL])).datasets] == ["ok"]


async def test_derived_listed_with_parents(engine):
    p = await _make(engine, "parent", columns={"cell_type": {"T": 5}},
                    entries=[("cell_type", "T", T_CELL)])
    c = await _make(engine, "child", columns={"cell_type": {"T": 2}}, primary_status="derived",
                    entries=[("cell_type", "T", T_CELL)])
    async with AsyncSession(engine, expire_on_commit=False) as s:
        s.add(DatasetLineage(dataset_id=c.id, derived_from_dataset_id=p.id))
        await s.commit()
    by = _by_slug(await _search(engine, [T_CELL]))
    assert (by["child"].primary_status, by["child"].derived_from) == ("derived", ["parent"])
    assert (by["parent"].primary_status, by["parent"].derived_from) == ("primary", [])


async def test_orphaned_entry_not_counted(engine):
    await _make(engine, "orph", columns={"cell_type": {"T": 5}},
                entries=[("cell_type", "T", T_CELL), ("cell_type", "Old T", T_CELL)])
    await _make(engine, "orph-only", columns={"cell_type": {"T new": 5}},
                entries=[("cell_type", "Old T", T_CELL)])
    r = await _search(engine, [T_CELL])
    assert [d.slug for d in r.datasets] == ["orph"]
    assert r.datasets[0].per_term[T_CELL].values == ["T"]
    assert r.datasets[0].per_term[T_CELL].cells == 5


async def test_unrecorded_values_cells_none(engine):
    md = _metadata({"cell_type": {"T": 5}}, recorded={})
    await _make(engine, "unrec", metadata=md, entries=[("cell_type", "T", T_CELL)])
    hit = (await _search(engine, [T_CELL])).datasets[0].per_term[T_CELL]
    assert (hit.cells, hit.values) == (None, ["T"])


async def test_unbound_field_entries_ignored(engine):
    await _make(engine, "unbound", columns={"cell_type": {"T": 5}},
                bindings={"cell_type": (None, None)}, entries=[("cell_type", "T", T_CELL)])
    assert (await _search(engine, [T_CELL])).datasets == []


async def test_sums_across_fields(engine):
    # Contrived (a CL term on a tissue value) to exercise one term matched through two fields.
    await _make(engine, "two", columns={"cell_type": {"T": 5}, "tissue": {"thymus T": 7}},
                entries=[("cell_type", "T", T_CELL), ("tissue", "thymus T", T_CELL)])
    hit = (await _search(engine, [T_CELL])).datasets[0].per_term[T_CELL]
    assert (hit.cells, hit.values) == (12, ["T", "thymus T"])


async def test_sorted_by_name(engine):
    for slug, name in (("z", "Beta"), ("a", "Gamma"), ("m", "Alpha")):
        await _make(engine, slug, name=name, columns={"cell_type": {"T": 1}},
                    entries=[("cell_type", "T", T_CELL)])
    assert [d.name for d in (await _search(engine, [T_CELL])).datasets] == ["Alpha", "Beta", "Gamma"]


@pytest_asyncio.fixture(loop_scope="session")
async def client(engine):
    app = create_app(Settings(database_url="sqlite+aiosqlite://", admin_api_key=API_KEY))
    app.state.db_engine = engine
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c


async def test_route_requires_admin(client):
    res = await client.get("/api/admin/term-search", params={"term": T_CELL})
    assert res.status_code in (401, 403)


async def test_route_returns_results(engine, client):
    await _make(engine, "r1", columns={"cell_type": {"T": 9}}, entries=[("cell_type", "T", T_CELL)])
    res = await client.get("/api/admin/term-search", params={"term": T_CELL}, headers=AUTH_HEADER)
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["terms"] == [{"term_id": T_CELL, "label": None}]
    assert body["datasets"][0]["slug"] == "r1"
    assert body["datasets"][0]["per_term"][T_CELL] == {"cells": 9, "values": ["T"],
                                                       "suggested": False}


async def test_route_unknown_term_200(client):
    res = await client.get("/api/admin/term-search", params={"term": "CL:9999999"},
                           headers=AUTH_HEADER)
    assert res.status_code == 200, res.text
    assert res.json()["datasets"] == []


async def test_term_count_limits(client):
    res = await client.get("/api/admin/term-search", headers=AUTH_HEADER)
    assert res.status_code == 422
    six = [f"CL:000000{i}" for i in range(6)]
    res = await client.get("/api/admin/term-search", params={"term": six}, headers=AUTH_HEADER)
    assert res.status_code == 422
    res = await client.get("/api/admin/term-search", params={"term": six[:5]}, headers=AUTH_HEADER)
    assert res.status_code == 200, res.text


async def test_query_count_does_not_grow_with_datasets(engine):
    async def run():
        with count_queries(engine) as counter:
            r = await _search(engine, [T_CELL, HUMAN])
        return len(r.datasets), counter["n"]

    async def add(i):
        await _make(engine, f"q{i}", columns={"cell_type": {"T": 5, "B": 3}, "tissue": {"lung": 8}},
                    bindings={"cell_type": ("cell_type", None), "tissue": ("tissue", None),
                              "organism": (None, "human")},
                    entries=[("cell_type", "T", T_CELL), ("cell_type", "B", B_CELL, "suggested"),
                             ("tissue", "lung", LUNG), ("organism", "human", HUMAN)])

    for i in range(2):
        await add(i)
    few = await run()
    for i in range(2, 8):
        await add(i)
    many = await run()
    assert (few[0], many[0]) == (2, 8)
    assert many[1] == few[1]
