import uuid
from datetime import timedelta

import pytest
import pytest_asyncio
from sqlmodel import SQLModel, select
from sqlmodel.ext.asyncio.session import AsyncSession

from cell_explorer_api.db import create_engine
from cell_explorer_api.db.models import Datasource, DatasourceType, DatasetValueMap, DatasetValueMapHistory, utcnow
from cell_explorer_api.services.value_map import store
from cell_explorer_api.services.value_map.store import Change, Skipped, apply_changes, restore_as_of, undo_batch
from factories import make_dataset, seed_reference_releases


@pytest_asyncio.fixture()
async def db():
    engine = create_engine("sqlite+aiosqlite://")
    async with engine.begin() as conn:
        await conn.run_sync(SQLModel.metadata.create_all)
    async with AsyncSession(engine, expire_on_commit=False) as session:
        await seed_reference_releases(session)
        source = Datasource(name="s", type=DatasourceType.S3_CLOUDFRONT, base_url="https://x.test")
        session.add(source)
        await session.flush()
        session.dataset_id = (await make_dataset(session, datasource=source, slug="d")).id
        await session.commit()
        yield session
    await engine.dispose()


async def _entries(db):
    rows = (await db.exec(select(DatasetValueMap).execution_options(populate_existing=True))).all()
    return {(e.field_key, e.source_value): (e.target, e.status) for e in rows}


async def _history(db):
    return (await db.exec(select(DatasetValueMapHistory).order_by(DatasetValueMapHistory.id))).all()


def _set(field, value, target, status="confirmed"):
    return Change(field, value, target, status)


async def test_undo_set_restores_previous_entry(db):
    await apply_changes(db, db.dataset_id, [_set("cell_type", "B", "CL:0000236")], actor="a", action="set")
    batch, _ = await apply_changes(db, db.dataset_id, [_set("cell_type", "B", "CL:0000084")], actor="a", action="set")
    undo, skipped = await undo_batch(db, db.dataset_id, batch, actor="u")
    assert skipped == [] and undo is not None
    assert await _entries(db) == {("cell_type", "B"): ("CL:0000236", "confirmed")}
    last = (await _history(db))[-1]
    assert (last.action, last.actor, last.batch_id) == ("undo", "u", undo)


async def test_undo_first_set_clears_entry(db):
    batch, _ = await apply_changes(db, db.dataset_id, [_set("cell_type", "B", "CL:0000236")], actor="a", action="set")
    await undo_batch(db, db.dataset_id, batch, actor="u")
    assert await _entries(db) == {}


async def test_undo_suggest_batch_skips_changed_since(db):
    changes = [_set("cell_type", v, t, "suggested") for v, t in
               [("a", "CL:0000236"), ("b", "CL:0000236"), ("c", "CL:0000236")]]
    batch, _ = await apply_changes(db, db.dataset_id, changes, actor="system", action="suggest")
    await apply_changes(db, db.dataset_id, [_set("cell_type", "b", "CL:0000236")], actor="a", action="confirm")
    undo, skipped = await undo_batch(db, db.dataset_id, batch, actor="u")
    assert skipped == [Skipped("cell_type", "b", "changed since")]
    assert await _entries(db) == {("cell_type", "b"): ("CL:0000236", "confirmed")}
    assert undo is not None


async def test_undo_clear_brings_entry_back(db):
    await apply_changes(db, db.dataset_id, [_set("cell_type", "B", "CL:0000236")], actor="a", action="set")
    batch, _ = await apply_changes(db, db.dataset_id, [Change("cell_type", "B", None, None)], actor="a", action="clear")
    assert await _entries(db) == {}
    await undo_batch(db, db.dataset_id, batch, actor="u")
    assert await _entries(db) == {("cell_type", "B"): ("CL:0000236", "confirmed")}


async def test_undo_of_undo_redoes(db):
    batch, _ = await apply_changes(db, db.dataset_id, [_set("cell_type", "B", "CL:0000236")], actor="a", action="set")
    undo, _ = await undo_batch(db, db.dataset_id, batch, actor="u")
    redo, _ = await undo_batch(db, db.dataset_id, undo, actor="u")
    assert redo is not None
    assert await _entries(db) == {("cell_type", "B"): ("CL:0000236", "confirmed")}


async def test_undo_unknown_or_other_dataset_batch_raises(db):
    with pytest.raises(LookupError):
        await undo_batch(db, db.dataset_id, uuid.uuid4(), actor="u")
    batch, _ = await apply_changes(db, db.dataset_id, [_set("cell_type", "B", "CL:0000236")], actor="a", action="set")
    with pytest.raises(LookupError):
        await undo_batch(db, uuid.uuid4(), batch, actor="u")


async def test_undo_everything_changed_returns_none_batch(db):
    batch, _ = await apply_changes(db, db.dataset_id, [_set("cell_type", "B", "CL:0000236")], actor="a", action="set")
    await apply_changes(db, db.dataset_id, [_set("cell_type", "B", "CL:0000084")], actor="a", action="set")
    n = len(await _history(db))
    undo, skipped = await undo_batch(db, db.dataset_id, batch, actor="u")
    assert undo is None and skipped == [Skipped("cell_type", "B", "changed since")]
    assert len(await _history(db)) == n


async def test_undo_target_no_longer_allowed_is_skipped(db, monkeypatch):
    await apply_changes(db, db.dataset_id, [_set("cell_type", "B", "CL:0000236")], actor="a", action="set")
    batch, _ = await apply_changes(db, db.dataset_id, [Change("cell_type", "B", None, None)], actor="a", action="clear")
    real = store.check_target

    async def fake(field_key, target):
        if target == "CL:0000236":
            raise store.InvalidTarget(field_key, "", target)
        return await real(field_key, target)

    monkeypatch.setattr(store, "check_target", fake)
    undo, skipped = await undo_batch(db, db.dataset_id, batch, actor="u")
    assert undo is None and skipped == [Skipped("cell_type", "B", "no longer allowed")]
    assert await _entries(db) == {}


async def test_restore_before_first_change_clears_everything(db):
    before = utcnow() - timedelta(seconds=1)
    await apply_changes(db, db.dataset_id, [_set("cell_type", "B", "CL:0000236"), _set("tissue", "gut", "UBERON:0000029")],
                        actor="a", action="set")
    batch, skipped = await restore_as_of(db, db.dataset_id, before, actor="r")
    assert skipped == [] and batch is not None
    assert await _entries(db) == {}
    restore_rows = [h for h in await _history(db) if h.action == "restore"]
    assert len(restore_rows) == 2 and {h.batch_id for h in restore_rows} == {batch}


async def test_restore_to_midpoint(db):
    await apply_changes(db, db.dataset_id, [_set("cell_type", "B", "CL:0000236")], actor="a", action="set")
    mid = utcnow()
    await apply_changes(db, db.dataset_id, [_set("cell_type", "B", "CL:0000084"), _set("cell_type", "T", "CL:0000084")],
                        actor="a", action="set")
    await restore_as_of(db, db.dataset_id, mid, actor="r")
    assert await _entries(db) == {("cell_type", "B"): ("CL:0000236", "confirmed")}


async def test_restore_brings_back_cleared_with_status(db):
    await apply_changes(db, db.dataset_id, [_set("cell_type", "B", "CL:0000236", "suggested")], actor="s", action="suggest")
    mid = utcnow()
    await apply_changes(db, db.dataset_id, [Change("cell_type", "B", None, None)], actor="a", action="clear")
    await restore_as_of(db, db.dataset_id, mid, actor="r")
    assert await _entries(db) == {("cell_type", "B"): ("CL:0000236", "suggested")}


async def test_restore_field_key_touches_only_that_field(db):
    before = utcnow() - timedelta(seconds=1)
    await apply_changes(db, db.dataset_id, [_set("cell_type", "B", "CL:0000236"), _set("tissue", "gut", "UBERON:0000029")],
                        actor="a", action="set")
    await restore_as_of(db, db.dataset_id, before, field_key="cell_type", actor="r")
    assert await _entries(db) == {("tissue", "gut"): ("UBERON:0000029", "confirmed")}


async def test_restore_noop_when_state_matches(db):
    await apply_changes(db, db.dataset_id, [_set("cell_type", "B", "CL:0000236")], actor="a", action="set")
    batch, skipped = await restore_as_of(db, db.dataset_id, utcnow() + timedelta(seconds=1), actor="r")
    assert batch is None and skipped == []


async def test_history_only_grows(db):
    batch, _ = await apply_changes(db, db.dataset_id, [_set("cell_type", "B", "CL:0000236")], actor="a", action="set")
    counts = [len(await _history(db))]
    await undo_batch(db, db.dataset_id, batch, actor="u")
    counts.append(len(await _history(db)))
    await restore_as_of(db, db.dataset_id, utcnow() - timedelta(days=1), actor="r")
    counts.append(len(await _history(db)))
    await restore_as_of(db, db.dataset_id, utcnow(), actor="r")
    counts.append(len(await _history(db)))
    assert counts == sorted(counts) and counts[1] > counts[0]


async def test_caller_held_objects_stay_usable(db):
    from cell_explorer_api.db.models import Dataset
    ds = await db.get(Dataset, db.dataset_id)
    batch, _ = await apply_changes(db, db.dataset_id, [_set("cell_type", "B", "CL:0000236")], actor="a", action="set")
    await undo_batch(db, db.dataset_id, batch, actor="u")
    assert ds.slug == "d"


async def test_undo_reads_each_ontology_once(db, monkeypatch):
    from cell_explorer_api.reference import terms

    changes = [_set("cell_type", v, t) for v, t in (
        ("B", "CL:0000236"), ("T", "CL:0000084"), ("NK", "CL:0000623"))]
    await apply_changes(db, db.dataset_id, changes, actor="a", action="set")
    batch, _ = await apply_changes(
        db, db.dataset_id, [Change("cell_type", v, None, None) for v in ("B", "T", "NK")],
        actor="a", action="clear")
    calls: list[str] = []
    real = terms.read_ontology
    monkeypatch.setattr(terms, "read_ontology", lambda name: calls.append(name) or real(name))
    undo, skipped = await undo_batch(db, db.dataset_id, batch, actor="u")
    assert undo is not None and skipped == []
    assert calls == ["CL"]
