"""Dataset store migrations: the backfilled store, then metadata moving onto it."""

import os
import sqlite3
import subprocess
import sys
import uuid
from pathlib import Path

API_ROOT = Path(__file__).resolve().parents[1]
PREVIOUS_HEAD = "a7c3e5d9b1f2"
STORES_REVISION = "f4a8c2d6b1e9"


def _alembic(url: str, target: str, command: str = "upgrade") -> None:
    subprocess.run(
        [sys.executable, "-m", "alembic", "-c", "alembic.ini", command, target],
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


def test_migration_moves_metadata_to_active_store(tmp_path):
    db = tmp_path / "m.db"
    url = f"sqlite+aiosqlite:///{db}"
    _alembic(url, PREVIOUS_HEAD)

    datasource_id = uuid.uuid4().hex
    dataset_id = uuid.uuid4().hex
    conn = sqlite3.connect(db)
    conn.execute(
        "INSERT INTO datasources (id, name, type, base_url, created_at, updated_at) "
        "VALUES (?, 'CDN', 's3_cloudfront', 'https://x.test', datetime('now'), datetime('now'))",
        (datasource_id,),
    )
    conn.execute(
        "INSERT INTO datasets (id, datasource_id, name, slug, path, is_public, "
        "required_roles, chat_enabled, anonymous_chat, mcp_enabled, facet_columns, "
        "created_at, updated_at) VALUES (?, ?, 'd', 'd', 'd.zarr', 0, '[]', 0, 0, 0, '{}', "
        "datetime('now'), datetime('now'))",
        (dataset_id, datasource_id),
    )
    conn.execute(
        "INSERT INTO dataset_metadata (dataset_id, n_obs, obsm_keys, obs_columns, "
        "var_columns, obs_facets, layers, last_attempt_at, status) "
        "VALUES (?, 42, '[\"X_umap\"]', '[]', '[]', '{}', '[]', datetime('now'), 'ok')",
        (dataset_id,),
    )
    conn.commit()
    conn.close()

    _alembic(url, STORES_REVISION)
    conn = sqlite3.connect(db)
    (store_id,) = conn.execute(
        "SELECT id FROM dataset_stores WHERE dataset_id = ? AND is_active", (dataset_id,)
    ).fetchone()
    conn.close()

    _alembic(url, "head")
    conn = sqlite3.connect(db)
    rows = conn.execute(
        "SELECT store_id, n_obs, obsm_keys, obsm_ncols FROM dataset_store_metadata"
    ).fetchall()
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    conn.close()
    assert rows == [(store_id, 42, '["X_umap"]', "{}")]
    assert "dataset_metadata" not in tables

    _alembic(url, STORES_REVISION, command="downgrade")
    conn = sqlite3.connect(db)
    rows = conn.execute("SELECT dataset_id, n_obs FROM dataset_metadata").fetchall()
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    conn.close()
    assert rows == [(dataset_id, 42)]
    assert "dataset_store_metadata" not in tables
