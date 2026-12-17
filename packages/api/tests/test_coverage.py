"""Admin mapping coverage across datasets: counts, sort, unbound fields, no store."""

from datetime import timedelta

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlmodel import SQLModel, select
from sqlmodel.ext.asyncio.session import AsyncSession

from cell_explorer_api.config import Settings
from cell_explorer_api.db import create_engine
from cell_explorer_api.db.models import (
    Collection,
    DatasetValueMap,
    Datasource,
    DatasourceType,
    utcnow,
)
from cell_explorer_api.main import create_app
from factories import count_queries, make_dataset, seed_reference_releases
from test_term_search import _metadata, _release

pytestmark = pytest.mark.asyncio(loop_scope="session")

API_KEY = "test-admin-key"
AUTH_HEADER = {"Authorization": f"Bearer {API_KEY}"}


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


async def _make(engine, slug, columns, entries=(), active=True, **fields):
    """`entries` = (field, value, target, status[, updated_at])."""
    async with AsyncSession(engine, expire_on_commit=False) as s:
        ds = (await s.exec(select(Datasource))).first()
        d = await make_dataset(s, datasource=ds, slug=slug, metadata=_metadata(columns),
                               bindings={c: (c, None) for c in columns}, **fields)
        if not active:
            from cell_explorer_api.db.models import DatasetStore
            st = (await s.exec(select(DatasetStore).where(DatasetStore.dataset_id == d.id))).one()
            st.is_active = False
            s.add(st)
        rel = await _release(s, "CL")
        for field, value, target, status, *rest in entries:
            row = DatasetValueMap(dataset_id=d.id, field_key=field, source_value=value,
                                  target=target, status=status, release_id=rel.id,
                                  updated_by="t")
            if rest:
                row.updated_at = rest[0]
            s.add(row)
        await s.commit()
        return d


async def _get(engine):
    app = create_app(Settings(database_url="sqlite+aiosqlite://", admin_api_key=API_KEY))
    app.state.db_engine = engine
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await c.get("/api/admin/coverage", headers=AUTH_HEADER)
    assert r.status_code == 200, r.text
    return {row["slug"]: row for row in r.json()["datasets"]}, [row["slug"] for row in r.json()["datasets"]]


async def test_coverage_counts(engine):
    await _make(engine, "counts", {"cell_type": {"a": 5, "b": 4, "c": 3, "d": 2}},
                entries=[("cell_type", "a", "CL:1", "confirmed"), ("cell_type", "b", "CL:2", "confirmed"),
                         ("cell_type", "c", "CL:3", "suggested")])
    rows, _ = await _get(engine)
    row = rows["counts"]
    ct = row["fields"][0]
    assert (ct["field"], ct["bound"], ct["total"]) == ("cell_type", True, 4)
    assert (ct["mapped"], ct["suggested"], ct["unmapped"], ct["flagged"], ct["orphaned"]) == (2, 1, 1, 0, 0)
    assert row["unconfirmed"] == 2
    assert ct["label"]


async def test_unbound_core_field_listed(engine):
    await _make(engine, "unbound", {"cell_type": {"a": 1}})
    rows, _ = await _get(engine)
    fields = rows["unbound"]["fields"]
    assert [f["field"] for f in fields][:5] == ["cell_type", "tissue", "disease", "assay", "organism"]
    tissue = fields[1]
    assert tissue["bound"] is False and tissue["total"] is None
    assert (tissue["mapped"], tissue["suggested"], tissue["unmapped"]) == (0, 0, 0)


async def test_coverage_sort(engine):
    await _make(engine, "few", {"cell_type": {"a": 1}}, name="Aaa")
    await _make(engine, "many", {"cell_type": {"a": 1, "b": 1, "c": 1}}, name="Zzz")
    _, order = await _get(engine)
    assert order.index("many") < order.index("few")


async def test_dataset_without_store_listed(engine):
    await _make(engine, "nostore", {"cell_type": {"a": 1}}, active=False, collection_id=None)
    rows, _ = await _get(engine)
    row = rows["nostore"]
    assert row["level"] == "not_explorable"
    assert row["unconfirmed"] == 0
    assert all(f["bound"] is False and f["total"] is None for f in row["fields"])
    assert [f["field"] for f in row["fields"]] == ["cell_type", "tissue", "disease", "assay", "organism"]


async def test_last_change(engine):
    newest = utcnow() + timedelta(days=1)
    await _make(engine, "changed", {"cell_type": {"a": 1, "b": 1}},
                entries=[("cell_type", "a", "CL:1", "confirmed", utcnow()),
                         ("cell_type", "b", "CL:2", "confirmed", newest)])
    await _make(engine, "untouched", {"cell_type": {"a": 1}})
    rows, _ = await _get(engine)
    assert rows["changed"]["last_change"].startswith(newest.isoformat()[:19])
    assert rows["untouched"]["last_change"] is None


async def test_query_count_does_not_grow_with_datasets(engine):
    from sqlmodel.ext.asyncio.session import AsyncSession as Session

    from cell_explorer_api.services.coverage import coverage

    async def run():
        async with Session(engine, expire_on_commit=False) as s:
            with count_queries(engine) as counter:
                r = await coverage(s)
        return len(r.datasets), counter["n"]

    async def add(i):
        await _make(engine, f"q{i}", {"cell_type": {"a": 2, "b": 1}, "tissue": {"x": 3}},
                    entries=[("cell_type", "a", "CL:1", "confirmed"), ("cell_type", "b", "CL:2", "suggested"),
                             ("cell_type", "gone", "CL:3", "confirmed")])

    for i in range(2):
        await add(i)
    await _make(engine, "q-nostore", {"cell_type": {"a": 1}}, active=False)
    few = await run()
    for i in range(2, 8):
        await add(i)
    many = await run()
    assert (few[0], many[0]) == (3, 9)
    assert many[1] == few[1]


async def test_missing_lists_next_level(engine):
    """`missing` holds the items blocking the level above the row's level only."""
    core = {"cell_type": {"T": 3}, "tissue": {"lung": 3}, "disease": {"normal": 3},
            "assay": {"10x": 3}, "organism": {"human": 3}}
    descriptors = {"x_value_type": "log1p", "gene_symbol_column": "gene_name",
                   "gene_id_type": "symbol", "gene_reference": "unknown"}
    async with AsyncSession(engine, expire_on_commit=False) as s:
        ds = (await s.exec(select(Datasource))).first()
        await make_dataset(s, datasource=ds, slug="m-unharvested")
        for slug in ("m-described", "m-harmonised"):
            d = await make_dataset(s, datasource=ds, slug=slug,
                                   metadata=_metadata(core) | {"descriptors": descriptors},
                                   bindings={c: (c, None) for c in core})
            if slug == "m-harmonised":
                s.add_all([DatasetValueMap(dataset_id=d.id, field_key=c, source_value=next(iter(v)),
                                           target="x:1", status="confirmed", updated_by="t")
                           for c, v in core.items()])
        await s.commit()
    await _make(engine, "m-nostore", {"cell_type": {"a": 1}}, active=False)
    await _make(engine, "m-explorable", {"cell_type": {"a": 1}})
    rows, _ = await _get(engine)

    def missing(slug):
        return [(m["text"], m["tab"], m["field"]) for m in rows[slug]["missing"]]

    assert rows["m-nostore"]["level"] == "not_explorable"
    assert missing("m-nostore") == [("No live store", "stores", None)]
    assert rows["m-unharvested"]["level"] == "not_explorable"
    assert missing("m-unharvested") == [("not harvested", "stores", None)]
    assert rows["m-explorable"]["level"] == "explorable"
    assert missing("m-explorable") == [
        ("Tissue: no column assigned", "fields", "tissue"), ("Disease: no column assigned", "fields", "disease"),
        ("Assay: no column assigned", "fields", "assay"), ("Organism: no column assigned", "fields", "organism"),
        ("Refresh metadata to record descriptors", "overview", None)]
    assert rows["m-described"]["level"] == "described"
    assert missing("m-described") == [
        (f"{label}: 1 value not confirmed", "ontology", key)
        for key, label in (("cell_type", "Cell type"), ("tissue", "Tissue"), ("disease", "Disease"),
                           ("assay", "Assay"), ("organism", "Organism"))]
    assert rows["m-harmonised"]["level"] == "harmonised"
    assert missing("m-harmonised") == []
