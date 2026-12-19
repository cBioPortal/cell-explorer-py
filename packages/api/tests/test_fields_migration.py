"""The fields migration: filters give their label / canonical / suggested to fields."""

import importlib.util
import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

from sqlmodel.ext.asyncio.session import AsyncSession

from cell_explorer_api.db import create_engine
from cell_explorer_api.db.models import Dataset, Datasource, DatasourceType, Field, Filter
from cell_explorer_api.services.fields import SCHEMA_FIELDS

API_ROOT = Path(__file__).resolve().parents[1]
PREVIOUS_HEAD = "c5e9a1b7d3f6"
FIELDS_REVISION = "b8e2f4a6c1d3"


def _alembic(url: str, target: str, command: str = "upgrade") -> None:
    subprocess.run(
        [sys.executable, "-m", "alembic", "-c", "alembic.ini", command, target],
        cwd=API_ROOT,
        env={**os.environ, "DATABASE_URL": url},
        check=True,
    )


def _old_db(tmp_path):
    db = tmp_path / "c.db"
    url = f"sqlite+aiosqlite:///{db}"
    _alembic(url, PREVIOUS_HEAD)
    conn = sqlite3.connect(db)
    conn.execute("UPDATE filters SET label = 'Organ / tissue' WHERE key = 'tissue'")
    conn.execute("UPDATE filters SET suggested = ? WHERE key = 'disease'",
                 (json.dumps(["condition", "dx"]),))
    conn.execute(
        "INSERT INTO filters (key, label, \"order\", canonical, suggested, enabled, "
        "created_at, updated_at) VALUES ('msi_status', 'MSI status', 50, 'msi_status', ?, 0, "
        "datetime('now'), datetime('now'))",
        (json.dumps(["MSI"]),),
    )
    conn.commit()
    conn.close()
    return db, url


def _load_migration(name):
    spec = importlib.util.spec_from_file_location(name, API_ROOT / f"alembic/versions/{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_schema_fields_match_the_frozen_migration_copies():
    seed = _load_migration("b8e2f4a6c1d3_fields").SEED_FIELDS
    added = _load_migration("e5a1c3b7d9f2_add_identifier_fields").NEW_FIELDS
    assert seed + added == SCHEMA_FIELDS


def test_filters_become_fields(tmp_path):
    db, url = _old_db(tmp_path)
    _alembic(url, "head")

    conn = sqlite3.connect(db)
    fields = {
        r[0]: r[1:] for r in conn.execute("SELECT key, label, kind, canonical, suggested FROM fields")
    }
    filters = conn.execute('SELECT key, "order", enabled FROM filters ORDER BY "order"').fetchall()
    filter_columns = {r[1]: r[3] for r in conn.execute("PRAGMA table_info(filters)")}
    kept = conn.execute("SELECT label, canonical FROM filters WHERE key = 'tissue'").fetchone()
    conn.close()

    assert set(fields) == {k for k, _, _ in SCHEMA_FIELDS} | {"msi_status"}
    assert fields["msi_status"] == ("MSI status", "custom", "msi_status", '["MSI"]')
    assert fields["tissue"][0] == "Organ / tissue"
    assert json.loads(fields["disease"][3]) == ["condition", "dx"]
    assert fields["is_primary"][2] == "is_primary_data"
    assert fields["organism"][:2] == ("Organism", "schema")
    assert filters == [
        ("tissue", 10, 1), ("cell_type", 20, 1), ("disease", 30, 1), ("assay", 40, 1),
        ("msi_status", 50, 0),
    ]
    # label / canonical / suggested stay one release for rolling deploys, now nullable.
    assert set(filter_columns) == {
        "key", "order", "enabled", "created_at", "updated_at", "label", "canonical", "suggested",
    }
    assert {k: filter_columns[k] for k in ("label", "canonical", "suggested")} == {
        "label": 0, "canonical": 0, "suggested": 0,
    }
    assert kept == ("Organ / tissue", "tissue")


def test_downgrade_restores_filter_columns(tmp_path):
    db, url = _old_db(tmp_path)
    _alembic(url, "head")
    # Edits the new app makes after the upgrade: on fields only; a new filter row
    # leaves the retired columns empty.
    conn = sqlite3.connect(db)
    conn.execute("UPDATE fields SET label = 'Tissue site', canonical = 'organ' WHERE key = 'tissue'")
    conn.execute("UPDATE fields SET suggested = ? WHERE key = 'msi_status'",
                 (json.dumps(["MSI", "msi"]),))
    conn.execute(
        "INSERT INTO fields (key, label, kind, canonical, suggested, created_at, updated_at) "
        "VALUES ('grade', 'Grade', 'custom', 'tumor_grade', '[\"grade\"]', "
        "datetime('now'), datetime('now'))"
    )
    conn.execute(
        'INSERT INTO filters (key, "order", enabled, created_at, updated_at) '
        "VALUES ('grade', 60, 1, datetime('now'), datetime('now'))"
    )
    conn.commit()
    conn.close()

    _alembic(url, PREVIOUS_HEAD, command="downgrade")

    conn = sqlite3.connect(db)
    rows = {
        r[0]: r[1:] for r in conn.execute(
            'SELECT key, label, canonical, suggested, "order", enabled FROM filters'
        )
    }
    notnull = {r[1]: r[3] for r in conn.execute("PRAGMA table_info(filters)")}
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    conn.close()

    assert "fields" not in tables
    assert rows["tissue"][:2] == ("Tissue site", "organ")
    assert json.loads(rows["disease"][2]) == ["condition", "dx"]
    assert rows["msi_status"] == ("MSI status", "msi_status", '["MSI", "msi"]', 50, 0)
    assert rows["grade"] == ("Grade", "tumor_grade", '["grade"]', 60, 1)
    assert set(rows) == {"tissue", "cell_type", "disease", "assay", "msi_status", "grade"}
    assert {k: notnull[k] for k in ("label", "canonical", "suggested")} == {
        "label": 1, "canonical": 1, "suggested": 1,
    }


async def test_app_models_insert_after_upgrade(tmp_path):
    """The new models leave out the retired columns; inserts must still succeed."""
    db, url = _old_db(tmp_path)
    _alembic(url, "head")

    engine = create_engine(url)
    async with AsyncSession(engine) as session:
        source = Datasource(name="CDN", type=DatasourceType.S3_CLOUDFRONT, base_url="https://x.test")
        session.add(source)
        await session.flush()
        session.add(Dataset(datasource_id=source.id, name="New", slug="new", path="new.zarr"))
        session.add(Field(key="grade", label="Grade", kind="custom", canonical="grade"))
        await session.flush()
        session.add(Filter(key="grade", order=60))
        await session.commit()
    await engine.dispose()

    conn = sqlite3.connect(db)
    facet_columns = conn.execute("SELECT facet_columns FROM datasets WHERE slug = 'new'").fetchone()
    grade = conn.execute('SELECT label, canonical, "order" FROM filters WHERE key = \'grade\'').fetchone()
    conn.close()
    assert json.loads(facet_columns[0]) == {}
    assert grade == (None, None, 60)
