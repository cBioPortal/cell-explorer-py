"""The fields migration: filters give their label / canonical / suggested to fields."""

import importlib.util
import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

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


def test_schema_fields_match_the_frozen_migration_copy():
    path = API_ROOT / "alembic/versions/b8e2f4a6c1d3_fields.py"
    spec = importlib.util.spec_from_file_location("fields_migration", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.SEED_FIELDS == SCHEMA_FIELDS


def test_filters_become_fields(tmp_path):
    db, url = _old_db(tmp_path)
    _alembic(url, "head")

    conn = sqlite3.connect(db)
    fields = {
        r[0]: r[1:] for r in conn.execute("SELECT key, label, kind, canonical, suggested FROM fields")
    }
    filters = conn.execute('SELECT key, "order", enabled FROM filters ORDER BY "order"').fetchall()
    filter_columns = {r[1] for r in conn.execute("PRAGMA table_info(filters)")}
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
    assert filter_columns == {"key", "order", "enabled", "created_at", "updated_at"}


def test_downgrade_restores_filter_columns(tmp_path):
    db, url = _old_db(tmp_path)
    _alembic(url, "head")
    _alembic(url, PREVIOUS_HEAD, command="downgrade")

    conn = sqlite3.connect(db)
    rows = {
        r[0]: r[1:] for r in conn.execute(
            'SELECT key, label, canonical, suggested, "order", enabled FROM filters'
        )
    }
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    conn.close()

    assert "fields" not in tables
    assert rows["tissue"][0] == "Organ / tissue"
    assert json.loads(rows["disease"][2]) == ["condition", "dx"]
    assert rows["msi_status"] == ("MSI status", "msi_status", '["MSI"]', 50, 0)
    assert set(rows) == {"tissue", "cell_type", "disease", "assay", "msi_status"}
