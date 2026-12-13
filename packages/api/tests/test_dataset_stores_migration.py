"""The dataset_stores migration backfills one active store per dataset."""

import os
import sqlite3
import subprocess
import sys
import uuid
from pathlib import Path

API_ROOT = Path(__file__).resolve().parents[1]
PREVIOUS_HEAD = "e3a9c7f1b2d4"


def _alembic(url: str, target: str) -> None:
    subprocess.run(
        [sys.executable, "-m", "alembic", "-c", "alembic.ini", "upgrade", target],
        cwd=API_ROOT,
        env={**os.environ, "DATABASE_URL": url},
        check=True,
    )


def test_migration_creates_one_active_store_per_dataset(tmp_path):
    db = tmp_path / "c.db"
    url = f"sqlite+aiosqlite:///{db}"
    _alembic(url, PREVIOUS_HEAD)

    datasource_id = uuid.uuid4().hex
    conn = sqlite3.connect(db)
    conn.execute(
        "INSERT INTO datasources (id, name, type, base_url, created_at, updated_at) "
        "VALUES (?, 'CDN', 's3_cloudfront', 'https://x.test', datetime('now'), datetime('now'))",
        (datasource_id,),
    )
    expected = {}
    for slug, path in (("one", "one.zarr"), ("two", "two.zarr")):
        dataset_id = uuid.uuid4().hex
        expected[dataset_id] = path
        conn.execute(
            "INSERT INTO datasets (id, datasource_id, name, slug, path, is_public, "
            "required_roles, chat_enabled, anonymous_chat, mcp_enabled, facet_columns, "
            "created_at, updated_at) VALUES (?, ?, ?, ?, ?, 0, '[]', 0, 0, 0, '{}', "
            "datetime('now'), datetime('now'))",
            (dataset_id, datasource_id, slug, slug, path),
        )
    conn.commit()
    conn.close()

    _alembic(url, "head")

    conn = sqlite3.connect(db)
    rows = conn.execute(
        "SELECT dataset_id, datasource_id, path, is_active, label FROM dataset_stores"
    ).fetchall()
    conn.close()
    assert len(rows) == 2
    for dataset_id, ds_id, path, is_active, label in rows:
        assert path == expected[dataset_id]
        assert ds_id == datasource_id
        assert is_active == 1
        assert label is None
