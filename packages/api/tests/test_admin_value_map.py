"""Admin value map routes: the map view with drift and flags, writes, suggestions, history.

Async, driven with `httpx.AsyncClient` + `ASGITransport` on the session loop the
`zarr_server` fixture runs on (a sync TestClient cannot reach it; see
test_admin_metadata_refresh.py).
"""

from datetime import datetime, timedelta, timezone

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlmodel import SQLModel, select
from sqlmodel.ext.asyncio.session import AsyncSession

from cell_explorer_api.config import Settings
from cell_explorer_api.db import create_engine
from cell_explorer_api.db.models import (
    Dataset,
    DatasetFieldBinding,
    DatasetStore,
    DatasetStoreMetadata,
    DatasetValueMap,
    DatasetValueMapHistory,
    Datasource,
    DatasourceType,
    Field,
    OntologyTerm,
    ReferenceRelease,
)
from cell_explorer_api.main import create_app
from cell_explorer_api.services import metadata_harvest
from cell_explorer_api.services.value_map import store
from factories import make_dataset, seed_reference_releases

pytestmark = pytest.mark.asyncio(loop_scope="session")

API_KEY = "test-admin-key"
AUTH_HEADER = {"Authorization": f"Bearer {API_KEY}"}
BASE = "/api/admin/datasets/vf/value-map"

T_CELL, B_CELL, NK_CELL = "CL:0000084", "CL:0000236", "CL:0000623"
# The fixture store pairs labels with made-up ids; real ones give file_ids suggestions.
REAL_PAIRS = {"T": [T_CELL], "B": [B_CELL], "NK": [NK_CELL, "CL:0000938"]}


@pytest_asyncio.fixture(loop_scope="session")
async def app(zarr_server, seed_filters):
    app = create_app(Settings(database_url="sqlite+aiosqlite://", admin_api_key=API_KEY))
    engine = create_engine("sqlite+aiosqlite://")
    async with engine.begin() as conn:
        await conn.run_sync(SQLModel.metadata.create_all)
    async with AsyncSession(engine, expire_on_commit=False) as session:
        ds = Datasource(name="Fixture", type=DatasourceType.S3_CLOUDFRONT, base_url=zarr_server)
        session.add(ds)
        seed_filters(session)
        await seed_reference_releases(session)
        session.add(Field(key="custom_big", label="Big", kind="custom", canonical="big"))
        await session.flush()
        await make_dataset(session, datasource=ds, slug="vf", path="value_facts_v3.zarr",
                           is_public=True)
        await session.commit()
    app.state.db_engine = engine
    yield app
    await engine.dispose()


@pytest_asyncio.fixture(loop_scope="session")
async def client(app):
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test", headers=AUTH_HEADER,
    ) as c:
        c.engine = app.state.db_engine  # for direct reads and edits in tests
        yield c


@pytest.fixture(autouse=True)
def no_auto_suggest(monkeypatch):
    """These tests start from an empty map; automatic suggestions after harvest have their own."""
    async def skip(*args, **kwargs):
        return None

    monkeypatch.setattr(metadata_harvest, "_auto_suggest", skip)


ID_COLUMN = "cell_type_ontology_term_id"


async def _set_id_column(client, field="cell_type", column=ID_COLUMN):
    return await client.put(f"/api/admin/datasets/vf/fields/{field}/id-column", json={"column": column})


async def _refresh(client, real_pairs=True):
    res = await client.post("/api/admin/datasets/vf/metadata/refresh")
    assert res.status_code == 200, res.text
    if real_pairs:
        res = await _set_id_column(client)
        assert res.status_code == 200, res.text
        async with AsyncSession(client.engine) as s:
            row = (await s.exec(select(DatasetStoreMetadata))).one()
            facts = {k: dict(v) for k, v in row.value_facts.items()}
            facts["cell_type"]["id_pairs"] = REAL_PAIRS
            row.value_facts = facts
            s.add(row)
            await s.commit()


async def _field(client, key="cell_type"):
    res = await client.get(BASE)
    assert res.status_code == 200, res.text
    return next(f for f in res.json()["fields"] if f["field"] == key)


def _rows(field):
    return {r["value"]: r for r in field["values"]}


async def _put(client, *changes, field="cell_type"):
    return await client.put(f"{BASE}/{field}", json={
        "changes": [{"value": v, "target": t, "status": "confirmed"} for v, t in changes]})


async def _db_rows(client, model):
    async with AsyncSession(client.engine) as s:
        return (await s.exec(select(model).execution_options(populate_existing=True))).all()


async def _legacy_constant(client, field, value):
    """A free-text constant set before constants on fields with terms became term picks."""
    async with AsyncSession(client.engine) as s:
        store = (await s.exec(select(DatasetStore).where(DatasetStore.is_active == True))).one()  # noqa: E712
        s.add(DatasetFieldBinding(store_id=store.id, field_key=field, constant=value))
        await s.commit()


async def test_not_recorded_before_harvest(client):
    res = await client.get(BASE)
    assert res.status_code == 200, res.text
    assert res.json() == {"fields": [], "recorded": False}


async def test_after_refresh_lists_values_and_counts(client):
    await _refresh(client)
    body = (await client.get(BASE)).json()
    assert body["recorded"] is True
    # custom_big resolves to the `big` column but is not a schema field
    assert [f["field"] for f in body["fields"]] == ["cell_type"]
    ct = body["fields"][0]
    assert (ct["column"], ct["constant"], ct["ontologies"], ct["release"], ct["placeholders"]) == (
        "cell_type", None, ["CL"], "CL v2026-03-26", ["unknown"])
    assert sorted(ct["values"], key=lambda r: r["value"]) == [
        {"value": v, "cells": 40, "entry": None} for v in ("B", "NK", "T")]
    assert ct["orphaned"] == []
    assert ct["counts"] == {"mapped": 0, "suggested": 0, "unmapped": 3, "flagged": 0}


async def test_suggest_ignores_pairs_from_old_detection(client):
    await _refresh(client, real_pairs=False)
    await _set_facts(client, "cell_type", id_pairs=REAL_PAIRS,
                     id_column="cell_type_ontology_term_id")
    res = await client.post(f"{BASE}/suggest", json={"field": "cell_type"})
    assert res.status_code == 200, res.text
    sources = {v: r["entry"]["source"] for v, r in _rows(await _field(client)).items() if r["entry"]}
    assert "file_ids" not in sources.values(), sources


async def _facts(client, column="cell_type"):
    async with AsyncSession(client.engine) as s:
        return (await s.exec(select(DatasetStoreMetadata))).one().value_facts[column]


async def test_setting_the_id_column_reads_pairs(client):
    await _refresh(client, real_pairs=False)
    res = await _set_id_column(client)
    assert res.status_code == 200, res.text
    assert (res.json()["column"], res.json()["id_column"]) == ("cell_type", ID_COLUMN)
    ct = await _facts(client)
    assert ct["id_column"] == ID_COLUMN
    assert ct["id_pairs"] == {"T": ["CL:1"], "B": ["CL:2"], "NK": ["CL:3", "CL:4"]}
    assert ct["counts"] == {"T": 40, "B": 40, "NK": 40}

    res = await _set_id_column(client, column=None)
    assert res.status_code == 200, res.text
    ct = await _facts(client)
    assert (ct["id_column"], ct["id_pairs"]) == (None, None)
    assert ct["counts"] == {"T": 40, "B": 40, "NK": 40}, "clearing keeps the counts"


async def test_refresh_pairs_with_the_admin_set_column(client):
    await _refresh(client, real_pairs=False)
    assert (await _set_id_column(client)).status_code == 200
    await _refresh(client, real_pairs=False)
    ct = await _facts(client)
    assert ct["id_column"] == ID_COLUMN and ct["id_pairs"]["T"] == ["CL:1"]


async def test_invalid_ids_fall_through_to_name_match(client):
    await _refresh(client, real_pairs=False)
    assert (await _set_id_column(client)).status_code == 200  # the file's ids are made up
    res = await client.post(f"{BASE}/suggest", json={"field": "cell_type"})
    assert res.status_code == 200, res.text
    sources = {r["entry"]["source"] for r in _rows(await _field(client)).values() if r["entry"]}
    assert sources and "file_ids" not in sources


async def test_saving_the_id_column_writes_nothing_before_reading_the_file(client, monkeypatch):
    """SQLite holds its write lock from the first write to commit: no write may precede the network read."""
    from sqlalchemy import event

    from cell_explorer_api.routes import admin_bindings

    await _refresh(client, real_pairs=False)
    writes: list[str] = []
    writes_before_read: list[list[str]] = []

    def record(conn, cursor, statement, *args):
        if statement.lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE")):
            writes.append(statement.split()[0])

    real_open = admin_bindings.open_store_zarr

    async def spy_open(*args, **kwargs):
        writes_before_read.append(list(writes))
        return await real_open(*args, **kwargs)

    monkeypatch.setattr(admin_bindings, "open_store_zarr", spy_open)
    event.listen(client.engine.sync_engine, "before_cursor_execute", record)
    try:
        res = await _set_id_column(client)
    finally:
        event.remove(client.engine.sync_engine, "before_cursor_execute", record)
    assert res.status_code == 200, res.text
    assert writes_before_read == [[]]
    assert writes, "the setting is still written, after the read"


async def test_switching_reads_from_reads_the_ids_for_the_new_column(client):
    await _refresh(client, real_pairs=False)
    assert (await _set_id_column(client)).status_code == 200
    res = await client.put("/api/admin/datasets/vf/fields/cell_type", json={"state": "column", "column": "big"})
    assert res.status_code == 200, res.text
    assert (res.json()["column"], res.json()["id_column"]) == ("big", ID_COLUMN)
    big = await _facts(client, "big")
    assert big["id_column"] == ID_COLUMN
    assert big["id_pairs"]["b0"] == ["CL:1"], "cell0 is T, whose id is CL:1"


async def test_switching_reads_from_with_unreadable_ids_saves_nothing(client, monkeypatch):
    await _refresh(client, real_pairs=False)
    assert (await _set_id_column(client)).status_code == 200

    async def fail(*args, **kwargs):
        return None, None

    monkeypatch.setattr(metadata_harvest, "count_and_pair", fail)
    res = await client.put("/api/admin/datasets/vf/fields/cell_type", json={"state": "column", "column": "big"})
    assert (res.status_code, res.json()["detail"]) == (502, f"Could not read {ID_COLUMN}")
    binding = next(b for b in (await client.get("/api/admin/datasets")).json()["datasets"][0]["bindings"]
                   if b["field"] == "cell_type")
    assert (binding["column"], binding["id_column"]) == ("cell_type", ID_COLUMN)


async def test_unreadable_id_column_saves_nothing(client, monkeypatch):
    await _refresh(client, real_pairs=False)

    async def fail(*args, **kwargs):
        return None, None

    monkeypatch.setattr(metadata_harvest, "count_and_pair", fail)
    res = await _set_id_column(client)
    assert (res.status_code, res.json()["detail"]) == (502, f"Could not read {ID_COLUMN}")
    cell_type = next(b for b in (await client.get("/api/admin/datasets")).json()["datasets"][0]["bindings"]
                     if b["field"] == "cell_type")
    assert (cell_type["state"], cell_type["id_column"]) == ("auto", None)
    assert (await _facts(client))["id_column"] is None


async def test_suggest_then_confirm_all(client):
    await _refresh(client)
    res = await client.post(f"{BASE}/suggest", json={"field": None})
    assert res.status_code == 200, res.text
    assert res.json()["applied"] == 3 and res.json()["batch_id"] and res.json()["skipped"] == []
    ct = await _field(client)
    t = _rows(ct)["T"]["entry"]
    assert (t["target"], t["label"], t["status"], t["source"], t["release"], t["flag"]) == (
        T_CELL, "T cell", "suggested", "file_ids", "CL v2026-03-26", None)
    assert t["updated_by"] == "ADMIN_API_KEY"
    assert _rows(ct)["NK"]["entry"]["source"] == "term_match"
    assert ct["counts"] == {"mapped": 0, "suggested": 3, "unmapped": 0, "flagged": 0}

    res = await client.post(f"{BASE}/cell_type/confirm", json={"values": ["T"]})
    assert res.status_code == 200, res.text
    assert res.json()["applied"] == 1
    res = await client.post(f"{BASE}/cell_type/confirm", json={"values": None})
    assert res.json()["applied"] == 2
    ct = await _field(client)
    assert ct["counts"] == {"mapped": 3, "suggested": 0, "unmapped": 0, "flagged": 0}
    t = _rows(ct)["T"]["entry"]
    assert (t["status"], t["source"]) == ("confirmed", "file_ids")
    # nothing left to confirm
    res = await client.post(f"{BASE}/cell_type/confirm", json={"values": None})
    assert res.json() == {"batch_id": None, "applied": 0, "skipped": []}


async def test_suggest_one_field_and_constant_is_primary(client):
    await _refresh(client)
    await _legacy_constant(client, "is_primary", "yes")
    ip = await _field(client, "is_primary")
    assert (ip["column"], ip["constant"], ip["ontologies"], ip["release"], ip["placeholders"]) == (
        None, "yes", [], None, [])
    assert ip["values"] == [{"value": "yes", "cells": 120, "entry": None}]

    res = await client.post(f"{BASE}/suggest", json={"field": "is_primary"})
    assert res.json()["applied"] == 1
    entry = (await _field(client, "is_primary"))["values"][0]["entry"]
    assert (entry["target"], entry["label"], entry["release"], entry["status"]) == (
        "true", None, None, "suggested")
    # cell_type was not suggested
    assert _rows(await _field(client))["T"]["entry"] is None


async def test_put_set_clear_and_mixed(client):
    await _refresh(client)
    res = await _put(client, ("T", T_CELL))
    assert res.status_code == 200, res.text
    assert res.json()["applied"] == 1 and res.json()["batch_id"]
    t = _rows(await _field(client))["T"]["entry"]
    assert (t["target"], t["status"], t["source"]) == (T_CELL, "confirmed", None)

    res = await _put(client, ("T", None), ("B", B_CELL))
    assert res.status_code == 200, res.text
    assert res.json()["applied"] == 2
    rows = _rows(await _field(client))
    assert rows["T"]["entry"] is None and rows["B"]["entry"]["target"] == B_CELL
    actions = sorted(h.action for h in await _db_rows(client, DatasetValueMapHistory))
    assert actions == ["clear", "set", "set"]
    # same again: nothing to do
    res = await _put(client, ("B", B_CELL))
    assert res.json() == {"batch_id": None, "applied": 0, "skipped": []}


async def test_mixed_put_is_one_batch_and_undoes_as_one(client):
    await _refresh(client)
    await _put(client, ("T", T_CELL))
    mixed = (await _put(client, ("T", None), ("B", B_CELL))).json()["batch_id"]
    batches = (await client.get(f"{BASE}/history")).json()["batches"]
    assert len(batches) == 2 and batches[0]["batch_id"] == mixed
    assert (batches[0]["action"], batches[0]["count"]) == ("mixed", 2)
    in_batch = [h for h in await _db_rows(client, DatasetValueMapHistory) if str(h.batch_id) == mixed]
    assert sorted((h.source_value, h.action) for h in in_batch) == [("B", "set"), ("T", "clear")]

    res = await client.post(f"{BASE}/undo", json={"batch_id": mixed})
    assert res.json()["applied"] == 2 and res.json()["skipped"] == []
    rows = _rows(await _field(client))
    assert rows["T"]["entry"]["target"] == T_CELL and rows["B"]["entry"] is None


async def test_suggest_all_fields_is_one_batch_and_undoes_as_one(client):
    await _refresh(client)
    await _legacy_constant(client, "is_primary", "yes")
    res = await client.post(f"{BASE}/suggest", json={"field": None})
    assert res.json()["applied"] == 4
    batches = (await client.get(f"{BASE}/history")).json()["batches"]
    assert len(batches) == 1 and batches[0]["batch_id"] == res.json()["batch_id"]
    assert (batches[0]["action"], batches[0]["field_keys"], batches[0]["count"]) == (
        "suggest", ["cell_type", "is_primary"], 4)

    res = await client.post(f"{BASE}/undo", json={"batch_id": res.json()["batch_id"]})
    assert res.json()["applied"] == 4 and res.json()["skipped"] == []
    assert await _db_rows(client, DatasetValueMap) == []


async def test_confirm_skips_a_target_no_longer_allowed(client, monkeypatch):
    await _refresh(client)
    await client.post(f"{BASE}/suggest", json={"field": "cell_type"})
    allowed = store.allowed_term
    monkeypatch.setattr(store, "allowed_term",
                        lambda field, term: None if term == NK_CELL else allowed(field, term))
    res = await client.post(f"{BASE}/cell_type/confirm", json={"values": None})
    assert res.status_code == 200, res.text
    assert res.json()["applied"] == 2 and res.json()["batch_id"]
    assert res.json()["skipped"] == [{"field": "cell_type", "value": "NK", "reason": "no longer allowed"}]
    rows = _rows(await _field(client))
    assert [rows[v]["entry"]["status"] for v in ("T", "B", "NK")] == ["confirmed", "confirmed", "suggested"]


async def test_confirm_reads_each_ontology_once(client, monkeypatch):
    from cell_explorer_api.reference import terms

    await _refresh(client)
    await client.post(f"{BASE}/suggest", json={"field": "cell_type"})
    calls: list[str] = []
    real = terms.read_ontology
    monkeypatch.setattr(terms, "read_ontology", lambda name: calls.append(name) or real(name))
    res = await client.post(f"{BASE}/cell_type/confirm", json={"values": None})
    assert res.json()["applied"] == 3
    assert calls == ["CL"]


async def test_put_invalid_target_changes_nothing(client):
    await _refresh(client)
    res = await _put(client, ("T", T_CELL), ("B", "UBERON:0000029"))
    assert res.status_code == 422
    assert "UBERON:0000029" in res.json()["detail"] and "'B'" in res.json()["detail"]
    assert await _db_rows(client, DatasetValueMap) == []
    assert await _db_rows(client, DatasetValueMapHistory) == []


async def test_put_rejects_a_value_named_twice(client):
    await _refresh(client)
    res = await _put(client, ("T", T_CELL), ("T", None))
    assert res.status_code == 422
    assert await _db_rows(client, DatasetValueMap) == []


async def test_rebinding_orphans_old_entries(client):
    await _refresh(client)
    await client.post(f"{BASE}/suggest", json={"field": "cell_type"})
    res = await client.put("/api/admin/datasets/vf/fields/cell_type",
                           json={"state": "column", "column": "big"})
    assert res.status_code == 200, res.text
    ct = await _field(client)
    assert ct["column"] == "big"
    assert len(ct["values"]) == 300
    assert all(r["entry"] is None for r in ct["values"])
    # The IDs column set by _refresh is read for the new column, which counts its cells too.
    assert sum(r["cells"] or 0 for r in ct["values"]) == 120
    assert {r["value"] for r in ct["orphaned"]} == {"T", "B", "NK"}
    assert all(r["entry"]["status"] == "suggested" for r in ct["orphaned"])
    assert ct["counts"] == {"mapped": 0, "suggested": 0, "unmapped": 300, "flagged": 0}
    # entries are kept, not deleted
    assert len(await _db_rows(client, DatasetValueMap)) == 3


async def test_confirm_all_leaves_orphaned_suggestions(client):
    await _refresh(client)
    await client.post(f"{BASE}/suggest", json={"field": "cell_type"})
    await client.put("/api/admin/datasets/vf/fields/cell_type", json={"state": "column", "column": "big"})
    async with AsyncSession(client.engine) as s:
        dataset_id = (await s.exec(select(DatasetValueMap.dataset_id))).first()
        s.add(DatasetValueMap(dataset_id=dataset_id, field_key="cell_type", source_value="b1",
                              target="unknown", status="suggested", suggestion_source="placeholder",
                              updated_by="system"))
        await s.commit()
    assert (await _field(client))["counts"]["suggested"] == 1, "the button's count"
    res = await client.post(f"{BASE}/cell_type/confirm", json={"values": None})
    assert res.status_code == 200, res.text
    assert res.json()["applied"] == 1
    ct = await _field(client)
    assert _rows(ct)["b1"]["entry"]["status"] == "confirmed"
    assert {r["entry"]["status"] for r in ct["orphaned"]} == {"suggested"}
    # named values are still confirmed, orphaned or not
    res = await client.post(f"{BASE}/cell_type/confirm", json={"values": ["T"]})
    assert res.json()["applied"] == 1


async def test_entry_on_an_older_release_is_flagged(client):
    await _refresh(client)
    await _put(client, ("T", T_CELL))
    async with AsyncSession(client.engine) as s:
        old = ReferenceRelease(kind="ontology", name="CL", version="v2020-01-01", active=False)
        s.add(old)
        await s.flush()
        s.add(OntologyTerm(release_id=old.id, term_id=T_CELL, label="T lymphocyte"))
        entry = (await s.exec(select(DatasetValueMap))).one()
        entry.release_id = old.id
        s.add(entry)
        await s.commit()
    ct = await _field(client)
    t = _rows(ct)["T"]["entry"]
    assert (t["flag"], t["release"], t["label"], t["replaced_by"]) == (
        "older_release", "CL v2020-01-01", "T lymphocyte", None)
    assert ct["counts"]["flagged"] == 1 and ct["counts"]["mapped"] == 1


async def test_deprecated_term_is_flagged_with_replacement(client):
    await _refresh(client)
    await _put(client, ("T", T_CELL))
    async with AsyncSession(client.engine) as s:
        term = (await s.exec(select(OntologyTerm).where(OntologyTerm.term_id == T_CELL))).one()
        term.deprecated, term.replaced_by = True, "CL:0000789"
        s.add(term)
        await s.commit()
    t = _rows(await _field(client))["T"]["entry"]
    assert (t["flag"], t["replaced_by"], t["release"]) == ("deprecated", "CL:0000789", "CL v2026-03-26")


async def test_history_newest_first_and_per_value(client):
    await _refresh(client)
    await _put(client, ("T", T_CELL))
    await _put(client, ("B", B_CELL))
    await _put(client, ("T", None))
    res = await client.get(f"{BASE}/history")
    assert res.status_code == 200, res.text
    batches = res.json()["batches"]
    assert [b["action"] for b in batches] == ["clear", "set", "set"]
    assert all(b["actor"] == "ADMIN_API_KEY" and b["field_keys"] == ["cell_type"] for b in batches)
    assert [b["count"] for b in batches] == [1, 1, 1]
    row = batches[0]["rows"][0]
    assert (row["field"], row["value"], row["old_target"], row["new_target"], row["action"]) == (
        "cell_type", "T", T_CELL, None, "clear")

    page = (await client.get(f"{BASE}/history", params={"limit": 1})).json()["batches"]
    assert [b["batch_id"] for b in page] == [batches[0]["batch_id"]]
    rest = (await client.get(f"{BASE}/history", params={"before": page[0]["at"]})).json()["batches"]
    assert [b["batch_id"] for b in rest] == [b["batch_id"] for b in batches[1:]]

    res = await client.get(f"{BASE}/cell_type/history", params={"value": "T"})
    assert res.status_code == 200, res.text
    assert [(r["action"], r["new_target"]) for r in res.json()["rows"]] == [
        ("clear", None), ("set", T_CELL)]


async def test_history_rows_capped_at_twenty(client):
    await _refresh(client)
    await client.put("/api/admin/datasets/vf/fields/cell_type", json={"state": "column", "column": "big"})
    res = await client.put(f"{BASE}/cell_type", json={
        "changes": [{"value": f"b{i}", "target": "unknown"} for i in range(25)]})
    assert res.json()["applied"] == 25
    batch = (await client.get(f"{BASE}/history")).json()["batches"][0]
    assert batch["count"] == 25 and len(batch["rows"]) == 20


async def test_undo_and_restore(client):
    await _refresh(client)
    start = datetime.now(timezone.utc) - timedelta(seconds=1)
    await _put(client, ("T", T_CELL))
    second = (await _put(client, ("T", B_CELL))).json()["batch_id"]

    res = await client.post(f"{BASE}/undo", json={"batch_id": second})
    assert res.status_code == 200, res.text
    assert res.json()["applied"] == 1 and res.json()["skipped"] == [] and res.json()["batch_id"]
    assert _rows(await _field(client))["T"]["entry"]["target"] == T_CELL

    res = await client.post(f"{BASE}/undo", json={"batch_id": second})
    assert res.json() == {"batch_id": None, "applied": 0, "skipped": [
        {"field": "cell_type", "value": "T", "reason": "changed since"}]}

    res = await client.post(f"{BASE}/restore", json={"at": start.isoformat(), "field": "cell_type"})
    assert res.status_code == 200, res.text
    assert res.json()["applied"] == 1 and res.json()["batch_id"]
    assert _rows(await _field(client))["T"]["entry"] is None
    actions = [h.action for h in await _db_rows(client, DatasetValueMapHistory)]
    assert actions.count("restore") == 1 and actions.count("undo") == 1

    # naive `at` is UTC: now (naive UTC) brings nothing to change
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    res = await client.post(f"{BASE}/restore", json={"at": now.isoformat(), "field": None})
    assert res.json() == {"batch_id": None, "applied": 0, "skipped": []}


async def test_undo_unknown_batch_is_404(client):
    await _refresh(client)
    res = await client.post(f"{BASE}/undo", json={"batch_id": "00000000-0000-0000-0000-000000000000"})
    assert res.status_code == 404


async def test_requires_admin(app):
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as anon:
        assert (await anon.get(BASE)).status_code == 403
        assert (await anon.put(f"{BASE}/cell_type", json={"changes": []})).status_code == 403


async def test_unknown_dataset_and_field_are_404(client):
    assert (await client.get("/api/admin/datasets/nope/value-map")).status_code == 404
    assert (await _put(client, ("T", T_CELL), field="nope")).status_code == 404
    assert (await _put(client, ("T", "true"), field="custom_big")).status_code == 404
    assert (await client.post(f"{BASE}/nope/confirm", json={"values": None})).status_code == 404
    assert (await client.get(f"{BASE}/custom_big/history", params={"value": "x"})).status_code == 404
    assert (await client.post(f"{BASE}/suggest", json={"field": "nope"})).status_code == 404
    res = await client.post(f"{BASE}/restore", json={"at": "2026-01-01T00:00:00", "field": "nope"})
    assert res.status_code == 404


# --- organism: a fixed list of NCBITaxon ids, not a vendored ontology ---


async def _set_facts(client, column, **changes):
    async with AsyncSession(client.engine) as s:
        row = (await s.exec(select(DatasetStoreMetadata))).one()
        facts = {k: dict(v) for k, v in row.value_facts.items()}
        facts[column].update(changes)
        row.value_facts = facts
        s.add(row)
        await s.commit()


async def test_organism_constant_suggest_confirm_and_label(client):
    await _refresh(client)
    await _legacy_constant(client, "organism", "Homo sapiens")
    res = await client.post(f"{BASE}/suggest", json={"field": "organism"})
    assert res.status_code == 200, res.text
    assert res.json()["applied"] == 1
    entry = (await _field(client, "organism"))["values"][0]["entry"]
    assert (entry["target"], entry["status"], entry["source"], entry["release"]) == (
        "NCBITaxon:9606", "suggested", "term_match", None)
    res = await client.post(f"{BASE}/organism/confirm", json={"values": None})
    assert res.status_code == 200, res.text
    assert res.json()["applied"] == 1 and res.json()["skipped"] == []
    entry = (await _field(client, "organism"))["values"][0]["entry"]
    assert (entry["target"], entry["status"], entry["label"], entry["flag"]) == (
        "NCBITaxon:9606", "confirmed", "Homo sapiens", None)


async def test_organism_set_by_hand_and_from_file_ids(client):
    await _refresh(client)
    res = await client.put("/api/admin/datasets/vf/fields/organism",
                           json={"state": "column", "column": "big"})
    assert res.status_code == 200, res.text
    res = await _set_id_column(client, "organism")
    assert res.status_code == 200, res.text
    await _set_facts(client, "big", id_pairs={"b0": ["NCBITaxon:10090"]})
    res = await client.post(f"{BASE}/suggest", json={"field": "organism"})
    assert res.status_code == 200, res.text
    b0 = _rows(await _field(client, "organism"))["b0"]["entry"]
    assert (b0["target"], b0["source"], b0["label"]) == ("NCBITaxon:10090", "file_ids", "Mus musculus")
    res = await _put(client, ("b1", "NCBITaxon:9606"), field="organism")
    assert res.status_code == 200, res.text
    assert _rows(await _field(client, "organism"))["b1"]["entry"]["label"] == "Homo sapiens"
    res = await _put(client, ("b2", "NCBITaxon:7227"), field="organism")
    assert res.status_code == 422


# --- a constant on a field with terms picks a term ---


FIELDS = "/api/admin/datasets/vf/fields"


async def _constant(client, key, term):
    return await client.put(f"{FIELDS}/{key}", json={"state": "constant", "term": term})


async def _entries(client, field):
    return {r.source_value: (r.target, r.status)
            for r in await _db_rows(client, DatasetValueMap) if r.field_key == field}


async def _store_with(client, **constants):
    """A second (draft) version of vf whose bindings are these constants."""
    async with AsyncSession(client.engine) as s:
        ds = (await s.exec(select(Dataset).where(Dataset.slug == "vf"))).one()
        store = DatasetStore(dataset_id=ds.id, datasource_id=ds.datasource_id,
                             path="v2.zarr", version=2, is_active=False)
        s.add(store)
        await s.flush()
        for key, constant in constants.items():
            s.add(DatasetFieldBinding(store_id=store.id, field_key=key, constant=constant))
        await s.commit()


async def test_constant_term_sets_label_and_confirms(client):
    await _refresh(client, real_pairs=False)
    res = await _constant(client, "organism", "NCBITaxon:9606")
    assert res.status_code == 200, res.text
    assert res.json()["constant"] == "Homo sapiens"
    entry = (await _field(client, "organism"))["values"][0]["entry"]
    assert (entry["target"], entry["status"]) == ("NCBITaxon:9606", "confirmed")
    batches = (await client.get(f"{BASE}/history")).json()["batches"]
    assert [(b["action"], b["count"]) for b in batches] == [("constant", 1)]


async def test_constant_on_term_field_needs_a_term(client):
    res = await client.put(f"{FIELDS}/organism", json={"state": "constant", "constant": "human"})
    assert (res.status_code, res.json()["detail"]) == (422, "term is required for Organism")


async def test_invalid_term_writes_nothing(client):
    await _refresh(client, real_pairs=False)
    res = await _constant(client, "organism", "NCBITaxon:0")
    assert (res.status_code, res.json()["detail"]) == (422, "'NCBITaxon:0' is not allowed for organism")
    assert [b for b in await _db_rows(client, DatasetFieldBinding) if b.field_key == "organism"] == []
    assert await _db_rows(client, DatasetValueMapHistory) == []


async def test_changing_constant_clears_old_entry(client):
    await _refresh(client, real_pairs=False)
    await _constant(client, "organism", "NCBITaxon:9606")
    res = await _constant(client, "organism", "NCBITaxon:10090")
    assert res.json()["constant"] == "Mus musculus"
    assert await _entries(client, "organism") == {"Mus musculus": ("NCBITaxon:10090", "confirmed")}
    batches = (await client.get(f"{BASE}/history")).json()["batches"]
    assert batches[0]["count"] == 2, "the new set and the old clear are one batch"


async def test_same_term_again_is_a_noop(client):
    await _refresh(client, real_pairs=False)
    await _constant(client, "organism", "NCBITaxon:9606")
    async with AsyncSession(client.engine) as s:
        before = (await s.exec(select(Dataset.updated_at))).one()
    assert (await _constant(client, "organism", "NCBITaxon:9606")).status_code == 200
    assert len(await _db_rows(client, DatasetValueMapHistory)) == 1
    async with AsyncSession(client.engine) as s:
        assert (await s.exec(select(Dataset.updated_at))).one() == before


async def test_pick_overwrites_a_suggested_entry(client):
    await _refresh(client, real_pairs=False)
    await client.put(f"{BASE}/organism", json={"changes": [
        {"value": "Homo sapiens", "target": "NCBITaxon:10090", "status": "suggested"}]})
    await _constant(client, "organism", "NCBITaxon:9606")
    assert await _entries(client, "organism") == {"Homo sapiens": ("NCBITaxon:9606", "confirmed")}


async def test_changing_constant_keeps_entry_another_version_uses(client):
    await _refresh(client, real_pairs=False)
    await _constant(client, "organism", "NCBITaxon:9606")
    await _store_with(client, organism="Homo sapiens")
    await _constant(client, "organism", "NCBITaxon:10090")
    assert await _entries(client, "organism") == {
        "Homo sapiens": ("NCBITaxon:9606", "confirmed"), "Mus musculus": ("NCBITaxon:10090", "confirmed")}


async def test_leaving_constant_for_column_with_that_value_keeps_entry(client):
    await _refresh(client, real_pairs=False)
    await _constant(client, "organism", "NCBITaxon:9606")
    await _set_facts(client, "big", values=["Homo sapiens", "b1"])
    res = await client.put(f"{FIELDS}/organism", json={"state": "column", "column": "big"})
    assert res.status_code == 200, res.text
    assert await _entries(client, "organism") == {"Homo sapiens": ("NCBITaxon:9606", "confirmed")}


async def test_leaving_constant_clears_its_entry(client):
    await _refresh(client, real_pairs=False)
    await _constant(client, "organism", "NCBITaxon:9606")
    assert (await client.put(f"{FIELDS}/organism", json={"state": "none"})).status_code == 200
    assert await _entries(client, "organism") == {}


async def test_is_primary_constant_true(client):
    await _refresh(client, real_pairs=False)
    res = await _constant(client, "is_primary", "true")
    assert res.json()["constant"] == "true"
    assert await _entries(client, "is_primary") == {"true": ("true", "confirmed")}


async def test_failed_map_write_keeps_the_old_constant(client, monkeypatch):
    """The binding is flushed before the map write; a failure there must take both back."""
    from cell_explorer_api.reference.terms import ReleaseMismatchError
    from cell_explorer_api.routes import admin_bindings

    await _refresh(client, real_pairs=False)
    await _constant(client, "organism", "NCBITaxon:9606")

    async def fail(*args, **kwargs):
        raise ReleaseMismatchError("NCBITaxon", "v1", "v2")

    monkeypatch.setattr(admin_bindings, "apply_changes", fail)
    res = await _constant(client, "organism", "NCBITaxon:10090")
    assert res.status_code == 409, res.text
    rows = [(b.field_key, b.constant) for b in await _db_rows(client, DatasetFieldBinding)]
    assert ("organism", "Homo sapiens") in rows and ("organism", "Mus musculus") not in rows
    assert await _entries(client, "organism") == {"Homo sapiens": ("NCBITaxon:9606", "confirmed")}
    assert len(await _db_rows(client, DatasetValueMapHistory)) == 1


async def test_undo_leaves_a_constant_pick_alone(client):
    await _refresh(client, real_pairs=False)
    await _constant(client, "organism", "NCBITaxon:9606")
    await _constant(client, "organism", "NCBITaxon:10090")
    batch = (await client.get(f"{BASE}/history")).json()["batches"][0]
    assert batch["action"] == "constant"
    res = await client.post(f"{BASE}/undo", json={"batch_id": batch["batch_id"]})
    assert res.json()["applied"] == 0
    assert {s["reason"] for s in res.json()["skipped"]} == {"set on Field mapping"}
    assert await _entries(client, "organism") == {"Mus musculus": ("NCBITaxon:10090", "confirmed")}


async def test_restore_keeps_a_constants_term(client):
    await _refresh(client, real_pairs=False)
    start = datetime.now(timezone.utc) - timedelta(seconds=1)
    await _constant(client, "organism", "NCBITaxon:9606")
    res = await client.post(f"{BASE}/restore", json={"at": start.isoformat(), "field": None})
    assert res.json()["applied"] == 0
    assert res.json()["skipped"] == [{"field": "organism", "value": "Homo sapiens", "reason": "set on Field mapping"}]
    assert await _entries(client, "organism") == {"Homo sapiens": ("NCBITaxon:9606", "confirmed")}


async def _admin_binding(client, field):
    datasets = (await client.get("/api/admin/datasets")).json()["datasets"]
    vf = next(d for d in datasets if d["slug"] == "vf")
    return next(b for b in vf["bindings"] if b["field"] == field)


async def _store_binding(client, field):
    stores = (await client.get("/api/admin/datasets/vf/stores")).json()["stores"]
    live = next(s for s in stores if s["is_active"])
    return next(b for b in live["bindings"] if b["field"] == field)


async def test_responses_carry_the_constant_term(client):
    await _refresh(client, real_pairs=False)
    res = await _constant(client, "organism", "NCBITaxon:9606")
    assert res.json()["constant_term"] == "NCBITaxon:9606"
    assert (await _admin_binding(client, "organism"))["constant_term"] == "NCBITaxon:9606"
    assert (await _store_binding(client, "organism"))["constant_term"] == "NCBITaxon:9606"
    assert (await _admin_binding(client, "cell_type"))["constant_term"] is None


async def test_legacy_constant_lists_and_cleans_up(client):
    await _refresh(client, real_pairs=False)
    await _legacy_constant(client, "organism", "human")
    await client.put(f"{BASE}/organism", json={"changes": [
        {"value": "human", "target": "NCBITaxon:9606", "status": "suggested"}]})
    binding = await _admin_binding(client, "organism")
    assert (binding["constant"], binding["constant_term"]) == ("human", None)
    assert (await client.put(f"{FIELDS}/organism", json={"state": "auto"})).status_code == 200
    assert await _entries(client, "organism") == {}


async def test_custom_field_constant_is_free_text(client):
    res = await client.put(f"{FIELDS}/custom_big", json={"state": "constant", "constant": "x"})
    assert (res.status_code, res.json()["constant"]) == (200, "x")
    res = await _constant(client, "custom_big", "x")
    assert (res.status_code, res.json()["detail"]) == (422, "Big has no terms")


# --- catalog errors are client errors, not 500s ---


async def test_release_mismatch_is_409(client):
    await _refresh(client)
    async with AsyncSession(client.engine) as s:
        cl = (await s.exec(select(ReferenceRelease).where(
            ReferenceRelease.name == "CL", ReferenceRelease.active == True))).one()  # noqa: E712
        cl.version = "v2000-01-01"
        s.add(cl)
        await s.commit()
    for res in (await _put(client, ("T", T_CELL)),
                await client.post(f"{BASE}/suggest", json={"field": "cell_type"})):
        assert res.status_code == 409, res.text
        assert res.json()["detail"].startswith("ontology release mismatch: CL release")
    assert await _db_rows(client, DatasetValueMap) == []


async def test_unknown_term_is_422(client, monkeypatch):
    from cell_explorer_api.reference.search import SearchEntry

    await _refresh(client)
    allowed = store.allowed_term
    monkeypatch.setattr(store, "allowed_term", lambda field, term: (
        SearchEntry(term, "ghost", (), "CL") if term == "CL:9999999" else allowed(field, term)))
    res = await _put(client, ("T", "CL:9999999"))
    assert res.status_code == 422, res.text
    assert res.json()["detail"] == "unknown term: CL:9999999"


# --- A draft store's values (?store=) ---


async def _add_draft(client):
    """A draft (live's links copied) whose file adds an `organ` column, linked to tissue."""
    from cell_explorer_api.db.models import Dataset, DatasetFieldBinding
    from cell_explorer_api.services.dataset_stores import add_store, get_active_store

    async with AsyncSession(client.engine, expire_on_commit=False) as s:
        dataset = (await s.exec(select(Dataset).where(Dataset.slug == "vf"))).one()
        live = await get_active_store(s, dataset.id)
        live_md = await s.get(DatasetStoreMetadata, live.id)
        draft = await add_store(s, dataset, datasource_id=live.datasource_id, path="draft.zarr")
        organ = ["adrenal gland"]
        s.add(DatasetStoreMetadata(
            store_id=draft.id, status="ok", fetched_at=live_md.fetched_at,
            obs_facets={**live_md.obs_facets,
                        "organ": {"dtype": "categorical", "cardinality": 1, "values": organ}},
            value_facts={**live_md.value_facts,
                         "organ": {"values": organ, "counts": {"adrenal gland": 5}}},
        ))
        s.add(DatasetFieldBinding(store_id=draft.id, field_key="tissue", source_column="organ"))
        await s.commit()
        return draft.id


async def test_value_map_lists_the_draft_values(client):
    await _refresh(client)
    draft = await _add_draft(client)
    res = await client.get(BASE, params={"store": str(draft)})
    assert res.status_code == 200, res.text
    tissue = next(f for f in res.json()["fields"] if f["field"] == "tissue")
    assert tissue["column"] == "organ"
    assert _rows(tissue)["adrenal gland"]["entry"] is None, "listed, unmapped"
    live = (await client.get(BASE)).json()
    assert all("adrenal gland" not in _rows(f) for f in live["fields"])


async def test_suggest_and_confirm_on_a_draft_use_its_values(client):
    await _refresh(client)
    draft = await _add_draft(client)
    params = {"store": str(draft)}
    assert (await client.post(f"{BASE}/suggest", json={"field": "tissue"})).json()["applied"] == 0
    res = await client.post(f"{BASE}/suggest", params=params, json={"field": "tissue"})
    assert res.status_code == 200, res.text
    assert res.json()["applied"] == 1
    assert (await client.post(f"{BASE}/tissue/confirm", json={})).json()["applied"] == 0
    res = await client.post(f"{BASE}/tissue/confirm", params=params, json={})
    assert res.json()["applied"] == 1
    entries = await _db_rows(client, DatasetValueMap)
    assert [(e.field_key, e.source_value, e.status) for e in entries] == [
        ("tissue", "adrenal gland", "confirmed")]


async def test_draft_value_map_keeps_live_values_out_of_orphaned(client):
    """A mapping the live store still uses is not orphaned on a draft that lacks the value."""
    from cell_explorer_api.db.models import Dataset, DatasetFieldBinding
    from cell_explorer_api.services.dataset_stores import add_store, get_active_store

    await _refresh(client)
    async with AsyncSession(client.engine, expire_on_commit=False) as s:
        dataset = (await s.exec(select(Dataset).where(Dataset.slug == "vf"))).one()
        live = await get_active_store(s, dataset.id)
        live_md = await s.get(DatasetStoreMetadata, live.id)
        organ_facet = {"dtype": "categorical", "cardinality": 1, "values": ["adrenal gland"]}
        live_md.obs_facets = {**live_md.obs_facets, "organ": organ_facet}
        live_md.value_facts = {**live_md.value_facts,
                               "organ": {"values": ["adrenal gland"], "counts": {"adrenal gland": 5}}}
        s.add(live_md)
        s.add(DatasetFieldBinding(store_id=live.id, field_key="tissue", source_column="organ"))
        await s.flush()
        draft = await add_store(s, dataset, datasource_id=live.datasource_id, path="draft.zarr")
        s.add(DatasetStoreMetadata(
            store_id=draft.id, status="ok", fetched_at=live_md.fetched_at,
            obs_facets={**live_md.obs_facets, "organ": {**organ_facet, "values": ["kidney"]}},
            value_facts={**live_md.value_facts,
                         "organ": {"values": ["kidney"], "counts": {"kidney": 5}}},
        ))
        for value in ("adrenal gland", "liver"):
            s.add(DatasetValueMap(dataset_id=dataset.id, field_key="tissue", source_value=value,
                                  target="UBERON:0002369", status="confirmed", updated_by="t"))
        await s.commit()
        draft_id = draft.id

    res = await client.get(BASE, params={"store": str(draft_id)})
    assert res.status_code == 200, res.text
    tissue = next(f for f in res.json()["fields"] if f["field"] == "tissue")
    assert list(_rows(tissue)) == ["kidney"]
    assert [r["value"] for r in tissue["orphaned"]] == ["liver"], "live still records adrenal gland"
    live_tissue = await _field(client, "tissue")
    assert [r["value"] for r in live_tissue["orphaned"]] == ["liver"]
