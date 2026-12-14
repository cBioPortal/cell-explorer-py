"""The migration that drops datasets.facet_columns once bindings replace it."""

import json
import os
import sqlite3
import subprocess
import sys
import uuid
from pathlib import Path

API_ROOT = Path(__file__).resolve().parents[1]
BINDINGS_REVISION = "d1f3a5c7e9b2"
DROP_REVISION = "f2a4c6e8b0d1"


def _alembic(url: str, target: str, command: str = "upgrade") -> None:
    subprocess.run(
        [sys.executable, "-m", "alembic", "-c", "alembic.ini", command, target],
        cwd=API_ROOT,
        env={**os.environ, "DATABASE_URL": url},
        check=True,
    )


# slug -> binding rows (field_key, source_column, constant)
BINDINGS = {
    "mixed": [("tissue", "organ", None), ("cell_type", None, None), ("organism", None, "Homo sapiens")],
    "constant_only": [("disease", None, "healthy")],
    "plain": [],
}


def _db_at_bindings(tmp_path):
    db = tmp_path / "c.db"
    url = f"sqlite+aiosqlite:///{db}"
    _alembic(url, BINDINGS_REVISION)
    conn = sqlite3.connect(db)
    now = "datetime('now')"
    source = uuid.uuid4().hex
    conn.execute(
        "INSERT INTO datasources (id, name, type, base_url, created_at, updated_at) "
        f"VALUES (?, 'CDN', 's3_cloudfront', 'https://x.test', {now}, {now})",
        (source,),
    )
    for slug, rows in BINDINGS.items():
        dataset_id = uuid.uuid4().hex
        conn.execute(
            "INSERT INTO datasets (id, datasource_id, name, slug, path, is_public, "
            "required_roles, chat_enabled, anonymous_chat, mcp_enabled, facet_columns, "
            f"created_at, updated_at) VALUES (?, ?, ?, ?, ?, 1, '[]', 0, 0, 0, '{{}}', {now}, {now})",
            (dataset_id, source, slug, slug, slug),
        )
        conn.execute(
            "INSERT INTO dataset_stores (id, dataset_id, datasource_id, path, is_active, "
            f"descriptor_overrides, created_at, updated_at) VALUES (?, ?, ?, ?, 1, '{{}}', {now}, {now})",
            (uuid.uuid4().hex, dataset_id, source, slug),
        )
        for key, column, constant in rows:
            conn.execute(
                "INSERT INTO dataset_field_bindings (id, dataset_id, field_key, source_column, "
                "constant) VALUES (?, ?, ?, ?, ?)",
                (uuid.uuid4().hex, dataset_id, key, column, constant),
            )
    conn.commit()
    conn.close()
    return db, url


def _dataset_columns(conn) -> set[str]:
    return {r[1] for r in conn.execute("PRAGMA table_info(datasets)")}


def test_upgrade_drops_facet_columns_and_keeps_bindings(tmp_path):
    db, url = _db_at_bindings(tmp_path)
    _alembic(url, DROP_REVISION)

    conn = sqlite3.connect(db)
    columns = _dataset_columns(conn)
    slugs = {r[0] for r in conn.execute("SELECT slug FROM datasets")}
    bindings = conn.execute("SELECT count(*) FROM dataset_field_bindings").fetchone()[0]
    stores = conn.execute("SELECT count(*) FROM dataset_stores").fetchone()[0]
    conn.close()

    assert "facet_columns" not in columns
    assert slugs == set(BINDINGS)
    assert bindings == sum(len(rows) for rows in BINDINGS.values())
    assert stores == len(BINDINGS)


def test_downgrade_rebuilds_facet_columns_from_bindings(tmp_path):
    db, url = _db_at_bindings(tmp_path)
    _alembic(url, DROP_REVISION)
    _alembic(url, BINDINGS_REVISION, command="downgrade")

    conn = sqlite3.connect(db)
    facet_columns = {
        r[0]: json.loads(r[1]) for r in conn.execute("SELECT slug, facet_columns FROM datasets")
    }
    bindings = conn.execute("SELECT count(*) FROM dataset_field_bindings").fetchone()[0]
    conn.close()

    # column -> its name, none -> null; constants have no facet_columns form; auto stays absent.
    assert facet_columns == {
        "mixed": {"tissue": "organ", "cell_type": None},
        "constant_only": {},
        "plain": {},
    }
    assert bindings == sum(len(rows) for rows in BINDINGS.values()), "bindings are kept"
