"""The per-store links migration: bindings and the default view move onto every store."""

import json
import os
import sqlite3
import subprocess
import sys
import uuid
from pathlib import Path

import pytest

API_ROOT = Path(__file__).resolve().parents[1]
BEFORE = "b9d2f6a8c4e1"
VIEW = {"category": "cell_type"}


def _alembic(url: str, target: str, command: str = "upgrade") -> None:
    subprocess.run(
        [sys.executable, "-m", "alembic", "-c", "alembic.ini", command, target],
        cwd=API_ROOT,
        env={**os.environ, "DATABASE_URL": url},
        check=True,
    )


@pytest.fixture()
def migrated(tmp_path):
    """A at the old revision: active store (no metadata row) + two inactive, one
    binding row and a view; B: one store, nothing else. Then upgraded to head."""
    db = tmp_path / "c.db"
    url = f"sqlite+aiosqlite:///{db}"
    _alembic(url, BEFORE)
    conn = sqlite3.connect(db)
    now = "datetime('now')"
    source = uuid.uuid4().hex
    conn.execute(
        "INSERT INTO datasources (id, name, type, base_url, created_at, updated_at) "
        f"VALUES (?, 'CDN', 's3_cloudfront', 'https://x.test', {now}, {now})",
        (source,),
    )
    ids = {"A": uuid.uuid4().hex, "B": uuid.uuid4().hex}
    stores = {"A": [uuid.uuid4().hex for _ in range(3)], "B": [uuid.uuid4().hex]}
    for slug, view in (("A", json.dumps(VIEW)), ("B", None)):
        conn.execute(
            "INSERT INTO datasets (id, datasource_id, name, slug, path, is_public, "
            "required_roles, default_view, chat_enabled, anonymous_chat, mcp_enabled, "
            f"facet_columns, created_at, updated_at) "
            f"VALUES (?, ?, ?, ?, ?, 1, '[]', ?, 0, 0, 0, '{{}}', {now}, {now})",
            (ids[slug], source, slug, slug, slug, view),
        )
        for i, store_id in enumerate(stores[slug]):
            conn.execute(
                "INSERT INTO dataset_stores (id, dataset_id, datasource_id, path, is_active, "
                f"descriptor_overrides, created_at, updated_at) "
                f"VALUES (?, ?, ?, ?, ?, '{{}}', {now}, {now})",
                (store_id, ids[slug], source, f"{slug}{i}.zarr", int(i == 0)),
            )
    conn.execute(
        "INSERT INTO dataset_field_bindings (id, dataset_id, field_key, source_column, constant) "
        "VALUES (?, ?, 'cell_type', 'ct', NULL)",
        (uuid.uuid4().hex, ids["A"]),
    )
    conn.commit()
    conn.close()
    _alembic(url, "head")
    return db, url, ids, stores


def _columns(conn, table):
    return {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}


def test_rows_move_to_every_store(migrated):
    db, _, _, stores = migrated
    conn = sqlite3.connect(db)
    rows = conn.execute(
        "SELECT store_id, field_key, source_column, constant FROM dataset_field_bindings"
    ).fetchall()
    conn.close()
    by_store = {}
    for store_id, key, column, constant in rows:
        by_store.setdefault(store_id, []).append((key, column, constant))
    assert by_store == {s: [("cell_type", "ct", None)] for s in stores["A"]}


def test_default_view_moves_to_every_store(migrated):
    db, _, _, stores = migrated
    conn = sqlite3.connect(db)
    views = dict(conn.execute("SELECT id, default_view FROM dataset_stores").fetchall())
    assert {s: json.loads(views[s]) for s in stores["A"]} == {s: VIEW for s in stores["A"]}
    assert views[stores["B"][0]] is None
    assert "default_view" not in _columns(conn, "datasets")
    assert "dataset_id" not in _columns(conn, "dataset_field_bindings")
    conn.close()


def test_downgrade_keeps_the_live_store(migrated):
    db, url, ids, _ = migrated
    _alembic(url, BEFORE, command="downgrade")
    conn = sqlite3.connect(db)
    rows = conn.execute(
        "SELECT dataset_id, field_key, source_column, constant FROM dataset_field_bindings"
    ).fetchall()
    views = dict(conn.execute("SELECT id, default_view FROM datasets").fetchall())
    conn.close()
    assert rows == [(ids["A"], "cell_type", "ct", None)]
    assert json.loads(views[ids["A"]]) == VIEW
    assert views[ids["B"]] is None
