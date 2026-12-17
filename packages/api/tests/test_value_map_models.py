"""Value map tables, the one-active-release index, and their migration."""

import os
import sqlite3
import subprocess
import sys
import uuid
from pathlib import Path

import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlmodel import SQLModel, select
from sqlmodel.ext.asyncio.session import AsyncSession

from cell_explorer_api.db import create_engine
from cell_explorer_api.db.models import (
    DatasetValueMap, DatasetValueMapHistory, Datasource, DatasourceType, ReferenceRelease,
)
from factories import make_dataset, seed_reference_releases

API_ROOT = Path(__file__).resolve().parents[1]
PREVIOUS = "c5e7a9b1d3f2"
REVISION = "a7c3e5b9d1f4"


@pytest_asyncio.fixture()
async def db():
    engine = create_engine("sqlite+aiosqlite://")
    async with engine.begin() as conn:
        await conn.run_sync(SQLModel.metadata.create_all)
    async with AsyncSession(engine, expire_on_commit=False) as session:
        await seed_reference_releases(session)
        await session.commit()
        yield session
    await engine.dispose()


async def _dataset(db):
    ds = Datasource(name="CDN", type=DatasourceType.S3_CLOUDFRONT, base_url="https://x.example")
    db.add(ds)
    await db.flush()
    dataset = await make_dataset(db, datasource=ds, slug="d1")
    await db.commit()
    return dataset


def _entry(dataset, source_value, **kw):
    return DatasetValueMap(
        dataset_id=dataset.id, field_key="tissue", source_value=source_value,
        target="UBERON:0002048", status="confirmed", updated_by="a", **kw,
    )


async def test_duplicate_entry_is_rejected(db):
    dataset = await _dataset(db)
    db.add(_entry(dataset, "lung"))
    await db.commit()
    db.add(_entry(dataset, "lung"))
    with pytest.raises(IntegrityError):
        await db.commit()
    await db.rollback()


async def test_values_differing_by_case_or_whitespace_coexist(db):
    dataset = await _dataset(db)
    db.add(_entry(dataset, "Normal"))
    db.add(_entry(dataset, "normal "))
    await db.commit()
    assert len((await db.exec(select(DatasetValueMap))).all()) == 2


async def test_deleting_dataset_deletes_map_and_history(db):
    dataset = await _dataset(db)
    db.add(_entry(dataset, "lung"))
    db.add(DatasetValueMapHistory(
        batch_id=uuid.uuid4(), dataset_id=dataset.id,
        field_key="tissue", source_value="lung", new_target="UBERON:0002048",
        new_status="confirmed", action="set", actor="a",
    ))
    await db.commit()
    await db.delete(dataset)
    await db.commit()
    assert (await db.exec(select(DatasetValueMap))).all() == []
    assert (await db.exec(select(DatasetValueMapHistory))).all() == []


async def test_second_active_release_is_rejected(db):
    db.add(ReferenceRelease(kind="ontology", name="CL", version="other", active=True))
    with pytest.raises(IntegrityError):
        await db.commit()
    await db.rollback()


async def test_second_active_genes_release_with_null_organism_is_rejected(db):
    db.add(ReferenceRelease(kind="genes", name="X", version="1", active=True))
    await db.commit()
    db.add(ReferenceRelease(kind="genes", name="X", version="2", active=True))
    with pytest.raises(IntegrityError):
        await db.commit()
    await db.rollback()


async def test_inactive_and_other_organism_releases_are_allowed(db):
    db.add(ReferenceRelease(kind="ontology", name="CL", version="old", active=False))
    db.add(ReferenceRelease(kind="genes", name="GENCODE", organism="rat", version="1"))
    await db.commit()


def _alembic(url: str, target: str, command: str = "upgrade") -> None:
    subprocess.run(
        [sys.executable, "-m", "alembic", "-c", "alembic.ini", command, target],
        cwd=API_ROOT, env={**os.environ, "DATABASE_URL": url}, check=True,
    )


def _tables(path) -> set[str]:
    conn = sqlite3.connect(path)
    try:
        return {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    finally:
        conn.close()


def test_migration_round_trips_and_guards_releases(tmp_path):
    path = tmp_path / "c.db"
    url = f"sqlite+aiosqlite:///{path}"
    _alembic(url, "head")
    assert {"dataset_value_map", "dataset_value_map_history"} <= _tables(path)
    conn = sqlite3.connect(path)
    cols = {r[1] for r in conn.execute("PRAGMA table_info(dataset_store_metadata)")}
    assert {"value_facts", "uns_facts"} <= cols
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO reference_releases (kind, name, organism, version, active, loaded_at) "
            "VALUES ('ontology', 'CL', NULL, 'dup', 1, '2026-01-01')"
        )
    conn.close()

    _alembic(url, PREVIOUS, command="downgrade")
    assert not _tables(path) & {"dataset_value_map", "dataset_value_map_history"}
    conn = sqlite3.connect(path)
    cols = {r[1] for r in conn.execute("PRAGMA table_info(dataset_store_metadata)")}
    conn.close()
    assert not cols & {"value_facts", "uns_facts"}

    _alembic(url, "head")
    assert {"dataset_value_map", "dataset_value_map_history"} <= _tables(path)
