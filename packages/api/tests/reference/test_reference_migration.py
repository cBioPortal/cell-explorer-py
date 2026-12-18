"""The reference-tables migration seeds one active release per vendored file."""

import os
import sqlite3
import subprocess
import sys
from pathlib import Path

from cell_explorer_api.reference.releases import REFERENCES

API_ROOT = Path(__file__).resolve().parents[2]
PREVIOUS = "d1f3a5c7e9b2"


def _alembic(url: str, target: str, command: str = "upgrade") -> None:
    subprocess.run(
        [sys.executable, "-m", "alembic", "-c", "alembic.ini", command, target],
        cwd=API_ROOT, env={**os.environ, "DATABASE_URL": url}, check=True,
    )


def test_migration_seeds_one_active_release_per_vendored_file(tmp_path):
    db = tmp_path / "c.db"
    _alembic(f"sqlite+aiosqlite:///{db}", "head")
    conn = sqlite3.connect(db)
    rows = conn.execute(
        "SELECT kind, name, organism, version, active, loaded_at FROM reference_releases"
    ).fetchall()
    conn.close()
    assert {r[:4] for r in rows} == {(r.kind, r.name, r.organism, r.version) for r in REFERENCES}
    assert len(rows) == len(REFERENCES)
    assert all(r[4] == 1 and r[5] for r in rows)


def test_downgrade_drops_reference_tables(tmp_path):
    db = tmp_path / "c.db"
    url = f"sqlite+aiosqlite:///{db}"
    _alembic(url, "head")
    _alembic(url, PREVIOUS, command="downgrade")
    conn = sqlite3.connect(db)
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    conn.close()
    assert not tables & {"reference_releases", "ontology_terms", "term_ancestors"}
