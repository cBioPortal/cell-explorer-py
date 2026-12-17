import pytest
import pytest_asyncio
from sqlmodel import SQLModel, select
from sqlmodel.ext.asyncio.session import AsyncSession

from cell_explorer_api.db import create_engine
from cell_explorer_api.db.models import Dataset, Datasource, DatasourceType, DatasetValueMap, DatasetValueMapHistory, OntologyTerm
from cell_explorer_api.reference.terms import active_release
from cell_explorer_api.services.value_map import store
from cell_explorer_api.services.value_map.store import (
    Change, InvalidTarget, apply_changes, apply_suggestions, check_target, has_terms, term_label,
)
from cell_explorer_api.services.value_map.suggest import Suggestion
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


async def _rows(db):
    return (await db.exec(select(DatasetValueMap).execution_options(populate_existing=True))).all(), (await db.exec(select(DatasetValueMapHistory))).all()


def _set(field, value, target):
    return Change(field, value, target, "confirmed")


async def test_set_writes_entry_and_history(db):
    batch, applied = await apply_changes(
        db, db.dataset_id, [_set("cell_type", "B cells", "CL:0000236")], actor="a@b", action="set")
    entries, history = await _rows(db)
    cl = await active_release(db, "ontology", "CL")
    assert len(applied) == 1 and len(entries) == 1 and len(history) == 1
    e, h = entries[0], history[0]
    assert (e.target, e.status, e.release_id, e.updated_by) == ("CL:0000236", "confirmed", cl.id, "a@b")
    assert (h.old_target, h.old_status, h.new_target, h.new_status) == (None, None, "CL:0000236", "confirmed")
    assert h.batch_id == batch and h.action == "set" and h.release_id == cl.id
    terms = (await db.exec(select(OntologyTerm).where(OntologyTerm.term_id == "CL:0000236"))).all()
    assert len(terms) == 1


async def test_same_change_again_is_noop(db):
    change = _set("cell_type", "B cells", "CL:0000236")
    await apply_changes(db, db.dataset_id, [change], actor="a", action="set")
    _, applied = await apply_changes(db, db.dataset_id, [change], actor="a", action="set")
    _, history = await _rows(db)
    assert applied == [] and len(history) == 1


async def test_change_existing_records_old_side(db):
    await apply_changes(db, db.dataset_id, [_set("cell_type", "B", "CL:0000236")], actor="a", action="set")
    await apply_changes(db, db.dataset_id, [_set("cell_type", "B", "CL:0000084")], actor="a", action="set")
    entries, history = await _rows(db)
    assert len(entries) == 1 and entries[0].target == "CL:0000084"
    assert history[1].old_target == "CL:0000236" and history[1].new_target == "CL:0000084"


async def test_invalid_target_writes_nothing(db):
    changes = [_set("cell_type", "B", "CL:0000236"), _set("cell_type", "gut", "UBERON:0000029")]
    with pytest.raises(InvalidTarget) as e:
        await apply_changes(db, db.dataset_id, changes, actor="a", action="set")
    assert (e.value.field_key, e.value.source_value, e.value.target) == (
        "cell_type", "gut", "UBERON:0000029")
    entries, history = await _rows(db)
    assert entries == [] and history == []


async def test_placeholders(db):
    with pytest.raises(InvalidTarget):
        await check_target("tissue", "na")
    assert await check_target("cancer_type", "na") is None
    await apply_changes(db, db.dataset_id, [_set("cancer_type", "n/a", "na")], actor="a", action="set")
    entries, _ = await _rows(db)
    assert entries[0].release_id is None


async def test_is_primary_and_unreferenced_field(db):
    with pytest.raises(InvalidTarget):
        await check_target("is_primary", "yes")
    assert await check_target("is_primary", "true") is None
    with pytest.raises(InvalidTarget):
        await check_target("custom_field", "true")


def test_has_terms():
    assert has_terms("organism") and has_terms("cell_type") and has_terms("is_primary")
    assert not has_terms("custom_field")


async def test_term_label(db):
    assert await term_label("organism", "NCBITaxon:9606") == "Homo sapiens"
    assert await term_label("cancer_type", "na") == "na"  # placeholder: itself
    assert await term_label("is_primary", "true") == "true"  # boolean: itself
    for field, term in (("organism", "NCBITaxon:0"), ("is_primary", "yes"), ("custom_field", "x")):
        with pytest.raises(InvalidTarget):
            await term_label(field, term)


async def test_clear_removes_entry_and_logs(db):
    await apply_changes(db, db.dataset_id, [_set("cell_type", "B", "CL:0000236")], actor="a", action="set")
    _, applied = await apply_changes(
        db, db.dataset_id, [Change("cell_type", "B", None, None)], actor="a", action="clear")
    entries, history = await _rows(db)
    assert len(applied) == 1 and entries == []
    h = history[-1]
    assert (h.old_target, h.old_status, h.new_target, h.new_status, h.action) == (
        "CL:0000236", "confirmed", None, None, "clear")
    # clearing a missing entry is a no-op
    _, applied = await apply_changes(
        db, db.dataset_id, [Change("cell_type", "B", None, None)], actor="a", action="clear")
    assert applied == [] and len((await _rows(db))[1]) == 2


async def test_batch_id_shared(db):
    batch, _ = await apply_changes(
        db, db.dataset_id, [_set("cell_type", "B", "CL:0000236"), _set("cell_type", "T", "CL:0000084")],
        actor="a", action="set")
    _, history = await _rows(db)
    assert {h.batch_id for h in history} == {batch}


async def test_apply_suggestions_skips_confirmed_and_respects_rank(db, monkeypatch):
    await apply_changes(db, db.dataset_id, [_set("cell_type", "conf", "CL:0000236")], actor="a", action="set")
    await apply_changes(db, db.dataset_id, [Change("cell_type", "fid", "CL:0000084", "suggested", "file_ids")],
                        actor="system", action="suggest")
    results = {
        "conf": Suggestion("CL:0000084", "file_ids"),
        "fid": Suggestion("CL:0000236", "term_match"),
        "new": Suggestion("CL:0000236", "term_match"),
    }
    monkeypatch.setattr(store, "suggest", lambda field, values, id_pairs: results)
    _, n = await apply_suggestions(db, db.dataset_id, "cell_type", list(results), None, actor="system")
    by = {e.source_value: e for e in (await _rows(db))[0]}
    assert n == 1
    assert by["conf"].target == "CL:0000236" and by["conf"].status == "confirmed"
    assert by["fid"].target == "CL:0000084"
    assert by["new"].status == "suggested" and by["new"].suggestion_source == "term_match"
    # a better source does replace
    results["new"] = Suggestion("CL:0000084", "file_ids")
    _, n = await apply_suggestions(db, db.dataset_id, "cell_type", ["new"], None, actor="system")
    assert n == 1
    assert {e.source_value: e for e in (await _rows(db))[0]}["new"].target == "CL:0000084"


async def test_caller_held_dataset_stays_usable(db):
    ds = await db.get(Dataset, db.dataset_id)
    await apply_changes(db, db.dataset_id, [_set("cell_type", "B", "CL:0000236")], actor="a", action="set")
    assert ds.slug == "d"


async def test_suggestions_then_changes_see_each_other(db, monkeypatch):
    monkeypatch.setattr(store, "suggest", lambda f, v, i: {"B": Suggestion("CL:0000236", "term_match")})
    await apply_suggestions(db, db.dataset_id, "cell_type", ["B"], None, actor="system")
    await apply_changes(db, db.dataset_id, [Change("cell_type", "B", "CL:0000236", "confirmed")],
                        actor="a", action="confirm")
    entries, history = await _rows(db)
    assert entries[0].status == "confirmed" and len(history) == 2
    assert history[1].old_status == "suggested"


async def test_confirm_keeps_source_and_repeat_is_noop(db):
    await apply_changes(db, db.dataset_id, [Change("cell_type", "B", "CL:0000236", "suggested", "term_match")],
                        actor="system", action="suggest")
    confirm = Change("cell_type", "B", "CL:0000236", "confirmed")
    _, applied = await apply_changes(db, db.dataset_id, [confirm], actor="a", action="confirm")
    entries, history = await _rows(db)
    assert len(applied) == 1 and len(history) == 2
    assert entries[0].status == "confirmed" and entries[0].suggestion_source == "term_match"
    _, applied = await apply_changes(db, db.dataset_id, [confirm], actor="a", action="confirm")
    assert applied == [] and len((await _rows(db))[1]) == 2
    await apply_changes(db, db.dataset_id, [_set("cell_type", "B", "CL:0000084")], actor="a", action="set")
    assert (await _rows(db))[0][0].suggestion_source is None


async def test_given_batch_id_is_shared_across_calls(db):
    import uuid

    batch = uuid.uuid4()
    first, _ = await apply_changes(
        db, db.dataset_id, [_set("cell_type", "B", "CL:0000236")], actor="a", action="set", batch_id=batch)
    second, _ = await apply_changes(
        db, db.dataset_id, [Change("cell_type", "B", None, None)], actor="a", action="clear", batch_id=batch)
    _, history = await _rows(db)
    assert first == second == batch
    assert [(h.batch_id, h.action) for h in history] == [(batch, "set"), (batch, "clear")]


@pytest.fixture()
def ontology_reads(monkeypatch):
    """Names of the ontologies `ensure_terms` parsed from disk."""
    from cell_explorer_api.reference import terms

    calls: list[str] = []
    real = terms.read_ontology

    def spy(name):
        calls.append(name)
        return real(name)

    monkeypatch.setattr(terms, "read_ontology", spy)
    return calls


async def test_a_batch_reads_each_ontology_once(db, ontology_reads):
    targets = ["CL:0000236", "CL:0000084", "CL:0000623", "CL:0000625", "CL:0000624"]
    changes = [_set("cell_type", f"v{i}", t) for i, t in enumerate(targets)]
    _, applied = await apply_changes(db, db.dataset_id, changes, actor="a", action="set")
    assert len(applied) == 5
    assert ontology_reads == ["CL"]
    terms = (await db.exec(select(OntologyTerm.term_id).where(
        OntologyTerm.term_id.in_(targets)))).all()
    assert sorted(terms) == sorted(targets)


async def test_two_ontologies_one_read_each(db, ontology_reads):
    changes = [_set("disease", "a", "MONDO:0004992"), _set("disease", "b", "MONDO:0005015"),
               _set("disease", "healthy", "PATO:0000461")]
    await apply_changes(db, db.dataset_id, changes, actor="a", action="set")
    assert sorted(ontology_reads) == ["MONDO", "PATO"]
