"""Dataset store migrations: the backfilled store, then metadata moving onto it."""

import json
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
    old_rows = conn.execute("SELECT dataset_id, n_obs FROM dataset_metadata").fetchall()
    conn.close()
    assert rows == [(store_id, 42, '["X_umap"]', "{}")]
    # Expand/contract: the old table stays for replicas still on the previous image.
    assert old_rows == [(dataset_id, 42)]


def test_downgrade_refreshes_old_metadata_from_active_stores(tmp_path):
    db = tmp_path / "d.db"
    url = f"sqlite+aiosqlite:///{db}"
    _alembic(url, PREVIOUS_HEAD)

    datasource_id = uuid.uuid4().hex
    kept, created_after = uuid.uuid4().hex, uuid.uuid4().hex
    conn = sqlite3.connect(db)
    conn.execute(
        "INSERT INTO datasources (id, name, type, base_url, created_at, updated_at) "
        "VALUES (?, 'CDN', 's3_cloudfront', 'https://x.test', datetime('now'), datetime('now'))",
        (datasource_id,),
    )
    conn.execute(
        "INSERT INTO datasets (id, datasource_id, name, slug, path, is_public, "
        "required_roles, chat_enabled, anonymous_chat, mcp_enabled, facet_columns, "
        "created_at, updated_at) VALUES (?, ?, 'k', 'k', 'k.zarr', 0, '[]', 0, 0, 0, '{}', "
        "datetime('now'), datetime('now'))",
        (kept, datasource_id),
    )
    conn.execute(
        "INSERT INTO dataset_metadata (dataset_id, n_obs, obsm_keys, obs_columns, "
        "var_columns, obs_facets, layers, last_attempt_at, status) "
        "VALUES (?, 42, '[]', '[]', '[]', '{}', '[]', datetime('now'), 'ok')",
        (kept,),
    )
    conn.commit()
    conn.close()

    _alembic(url, "head")
    # After the upgrade: the kept dataset switches to a new store with new
    # metadata, and a dataset is created that the old table never saw.
    conn = sqlite3.connect(db)
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("UPDATE dataset_stores SET is_active = 0 WHERE dataset_id = ?", (kept,))
    for dataset_id, n_obs in ((kept, 52), (created_after, 7)):
        if dataset_id == created_after:
            conn.execute(
                "INSERT INTO datasets (id, datasource_id, name, slug, path, is_public, "
                "required_roles, chat_enabled, anonymous_chat, mcp_enabled, "
                "created_at, updated_at) VALUES (?, ?, 'n', 'n', 'n.zarr', 0, '[]', 0, 0, 0, "
                "datetime('now'), datetime('now'))",
                (created_after, datasource_id),
            )
        store_id = uuid.uuid4().hex
        conn.execute(
            "INSERT INTO dataset_stores (id, dataset_id, datasource_id, path, version, "
            "is_active, descriptor_overrides, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, 1, '{}', datetime('now'), datetime('now'))",
            (store_id, dataset_id, datasource_id, f"{dataset_id}-v2.zarr",
             2 if dataset_id == kept else 1),
        )
        conn.execute(
            "INSERT INTO dataset_store_metadata (store_id, n_obs, last_attempt_at, status) "
            "VALUES (?, ?, datetime('now'), 'ok')",
            (store_id, n_obs),
        )
    conn.commit()
    conn.close()

    _alembic(url, STORES_REVISION, command="downgrade")
    conn = sqlite3.connect(db)
    rows = dict(conn.execute("SELECT dataset_id, n_obs FROM dataset_metadata").fetchall())
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    conn.close()
    assert rows == {kept: 52, created_after: 7}
    assert "dataset_store_metadata" not in tables

    # And back up again.
    _alembic(url, "head")
    conn = sqlite3.connect(db)
    (count,) = conn.execute("SELECT COUNT(*) FROM dataset_store_metadata").fetchone()
    conn.close()
    assert count == 2


DESCRIPTORS_REVISION = "c5e9a1b7d3f6"


def test_migration_backfills_gene_symbol_column(tmp_path):
    db = tmp_path / "desc.db"
    url = f"sqlite+aiosqlite:///{db}"
    _alembic(url, "a9d3e5f7c2b4")

    datasource_id = uuid.uuid4().hex
    conn = sqlite3.connect(db)
    conn.execute(
        "INSERT INTO datasources (id, name, type, base_url, created_at, updated_at) "
        "VALUES (?, 'CDN', 's3_cloudfront', 'https://x.test', datetime('now'), datetime('now'))",
        (datasource_id,),
    )
    cases = {
        "named": ('["gene_ids", "feature_name"]', "datetime('now')"),
        "unnamed": ('["gene_ids"]', "datetime('now')"),
        "never": ('["feature_name"]', "NULL"),
    }
    store_ids = {}
    for slug, (var_columns, fetched_at) in cases.items():
        dataset_id, store_id = uuid.uuid4().hex, uuid.uuid4().hex
        store_ids[slug] = store_id
        conn.execute(
            "INSERT INTO datasets (id, datasource_id, name, slug, path, is_public, "
            "required_roles, chat_enabled, anonymous_chat, mcp_enabled, facet_columns, "
            "created_at, updated_at) VALUES (?, ?, ?, ?, 'p.zarr', 0, '[]', 0, 0, 0, '{}', "
            "datetime('now'), datetime('now'))",
            (dataset_id, datasource_id, slug, slug),
        )
        conn.execute(
            "INSERT INTO dataset_stores (id, dataset_id, datasource_id, path, is_active, "
            "created_at, updated_at) VALUES (?, ?, ?, 'p.zarr', 1, "
            "datetime('now'), datetime('now'))",
            (store_id, dataset_id, datasource_id),
        )
        conn.execute(
            "INSERT INTO dataset_store_metadata (store_id, var_columns, fetched_at, "
            "last_attempt_at, status) VALUES (?, ?, " + fetched_at + ", datetime('now'), 'ok')",
            (store_id, var_columns),
        )
    conn.commit()
    conn.close()

    _alembic(url, "head")
    conn = sqlite3.connect(db)
    got = dict(conn.execute("SELECT store_id, descriptors FROM dataset_store_metadata").fetchall())
    conn.close()
    assert json.loads(got[store_ids["named"]]) == {"gene_symbol_column": "feature_name"}
    assert json.loads(got[store_ids["unnamed"]]) == {"gene_symbol_column": None}
    assert got[store_ids["never"]] is None

    _alembic(url, "a9d3e5f7c2b4", command="downgrade")
    conn = sqlite3.connect(db)
    columns = [r[1] for r in conn.execute("PRAGMA table_info(dataset_store_metadata)")]
    conn.close()
    assert "descriptors" not in columns
