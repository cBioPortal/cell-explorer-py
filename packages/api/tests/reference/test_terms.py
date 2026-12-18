import pytest
import pytest_asyncio
from sqlmodel import SQLModel, select
from sqlmodel.ext.asyncio.session import AsyncSession

from cell_explorer_api.db import create_engine
from cell_explorer_api.db.models import OntologyTerm, TermAncestor
from cell_explorer_api.reference.terms import (
    ReleaseMismatchError, UnknownTermError, active_release, ensure_terms,
)
from factories import seed_reference_releases


async def _session(seed: bool):
    engine = create_engine("sqlite+aiosqlite://")
    async with engine.begin() as conn:
        await conn.run_sync(SQLModel.metadata.create_all)
    async with AsyncSession(engine, expire_on_commit=False) as session:
        if seed:
            await seed_reference_releases(session)
            await session.commit()
        yield session
    await engine.dispose()


@pytest_asyncio.fixture()
async def db():
    async for s in _session(True):
        yield s


@pytest_asyncio.fixture()
async def db_without_releases():
    async for s in _session(False):
        yield s


async def test_ensure_terms_loads_term_and_ancestors(db):
    await ensure_terms(db, "CL", ["CL:0000084"])
    rel = await active_release(db, "ontology", "CL")
    labels = {r.term_id: r.label for r in (await db.exec(select(OntologyTerm))).all()}
    assert labels["CL:0000084"] == "T cell" and labels["CL:0000000"] == "cell"
    anc = (await db.exec(select(TermAncestor))).all()
    assert "CL:0000000" in {r.ancestor_id for r in anc}
    assert all(r.release_id == rel.id for r in anc)


async def test_ensure_terms_is_idempotent(db):
    await ensure_terms(db, "CL", ["CL:0000084"])
    n = len((await db.exec(select(OntologyTerm))).all())
    m = len((await db.exec(select(TermAncestor))).all())
    await ensure_terms(db, "CL", ["CL:0000084", "CL:0000000"])
    assert len((await db.exec(select(OntologyTerm))).all()) == n
    assert len((await db.exec(select(TermAncestor))).all()) == m


async def test_ensure_terms_unknown_inserts_nothing(db):
    with pytest.raises(UnknownTermError) as e:
        await ensure_terms(db, "CL", ["CL:0000084", "CL:9999999"])
    assert e.value.term_id == "CL:9999999"
    assert (await db.exec(select(OntologyTerm))).all() == []


async def test_ensure_terms_unknown_ontology(db):
    with pytest.raises(ValueError):
        await ensure_terms(db, "NOPE", ["x"])


async def test_ensure_terms_oncotree(db):
    await ensure_terms(db, "OncoTree", ["HGSOC"])
    labels = {r.term_id: r.label for r in (await db.exec(select(OntologyTerm))).all()}
    assert labels["HGSOC"] == "High-Grade Serous Ovarian Cancer"
    assert {"SOC", "OVT", "OVARY"} <= set(labels)
    assert "TISSUE" not in labels
    anc = {r.ancestor_id for r in (await db.exec(select(TermAncestor))).all()
           if r.term_id == "HGSOC"}
    assert anc == {"SOC", "OVT", "OVARY"}


async def test_active_release_missing_raises(db_without_releases):
    with pytest.raises(LookupError):
        await active_release(db_without_releases, "ontology", "CL")


async def test_ensure_terms_rejects_release_that_is_not_the_vendored_version(db):
    rel = await active_release(db, "ontology", "CL")
    rel.version = "1999-01-01"
    await db.flush()
    with pytest.raises(ReleaseMismatchError) as err:
        await ensure_terms(db, "CL", ["CL:0000084"])
    assert err.value.db_version == "1999-01-01" and err.value.ontology == "CL"
    assert (await db.exec(select(OntologyTerm))).all() == []
