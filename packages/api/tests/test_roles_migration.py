"""The roles migration backfills role names from existing users, grants and datasets."""

import json
import os
import sqlite3
import subprocess
import sys
import uuid
from pathlib import Path

API_ROOT = Path(__file__).parents[1]
PRIOR = "f4b1c8d2e9a3"


def _alembic(url: str, *args: str) -> None:
    subprocess.run(
        [sys.executable, "-m", "alembic", "-c", "alembic.ini", *args],
        cwd=API_ROOT,
        env={**os.environ, "DATABASE_URL": url},
        check=True,
    )


def test_upgrade_backfills_roles_and_downgrade_reverses(tmp_path):
    db = tmp_path / "cell_explorer.db"
    url = f"sqlite+aiosqlite:///{db}"
    _alembic(url, "upgrade", PRIOR)

    user_id, ds_id, src_id = (uuid.uuid4().hex for _ in range(3))
    seen = "2026-12-01 10:00:00"
    now = "2026-12-02 00:00:00"
    con = sqlite3.connect(db)
    con.execute(
        "INSERT INTO users (id, issuer, provider_sub, provider_roles, provider_roles_seen_at,"
        " first_seen_at, last_seen_at) VALUES (?, 'https://idp', 'u1', ?, ?, ?, ?)",
        (user_id, json.dumps(["kc-a", "admin"]), seen, now, now),
    )
    con.execute(
        "INSERT INTO users (id, issuer, provider_sub, provider_roles, provider_roles_seen_at,"
        " first_seen_at, last_seen_at) VALUES (?, 'https://idp', 'u2', ?, ?, ?, ?)",
        (uuid.uuid4().hex, json.dumps(["kc-a", "admin"]), "2026-12-05 09:00:00", now, now),
    )
    con.execute(
        "INSERT INTO user_roles (id, user_id, role, granted_at) VALUES (?, ?, 'app-b', ?)",
        (uuid.uuid4().hex, user_id, now),
    )
    con.execute(
        "INSERT INTO datasources (id, name, type, base_url, created_at, updated_at)"
        " VALUES (?, 's', 'S3_CLOUDFRONT', 'https://x', ?, ?)",
        (src_id, now, now),
    )
    con.execute(
        "INSERT INTO datasets (id, datasource_id, name, slug, path, is_public, required_roles,"
        " created_at, updated_at) VALUES (?, ?, 'd', 'd', 'd.zarr', 0, ?, ?, ?)",
        (ds_id, src_id, json.dumps(["ds-c"]), now, now),
    )
    con.commit()
    con.close()

    _alembic(url, "upgrade", "head")

    con = sqlite3.connect(db)
    rows = {r[0]: r[1] for r in con.execute("SELECT name, provider_seen_at FROM roles")}
    assert set(rows) == {"admin", "kc-a", "app-b", "ds-c"}
    assert rows["kc-a"] is not None and rows["admin"] is not None
    assert rows["app-b"] is None and rows["ds-c"] is None
    seen_rows = dict(con.execute("SELECT name, provider_last_seen_at FROM roles"))
    assert seen_rows["kc-a"].startswith("2026-12-05 09:00:00")  # latest holder, not earliest
    assert seen_rows["admin"].startswith("2026-12-05 09:00:00")
    assert seen_rows["app-b"] is None and seen_rows["ds-c"] is None
    assert con.execute("SELECT COUNT(*) FROM roles WHERE created_in_app").fetchone()[0] == 0
    assert con.execute("SELECT kind FROM users").fetchone()[0] == "person"
    con.close()

    _alembic(url, "downgrade", PRIOR)
    con = sqlite3.connect(db)
    tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert "roles" not in tables
    assert "kind" not in {r[1] for r in con.execute("PRAGMA table_info(users)")}
    con.close()


def test_empty_database_gets_empty_roles(tmp_path):
    url = f"sqlite+aiosqlite:///{tmp_path / 'cell_explorer.db'}"
    _alembic(url, "upgrade", "head")
    con = sqlite3.connect(tmp_path / "cell_explorer.db")
    assert con.execute("SELECT COUNT(*) FROM roles").fetchone()[0] == 0
    con.close()


def test_admin_not_provider_seen_when_only_granted_locally(tmp_path):
    db = tmp_path / "cell_explorer.db"
    url = f"sqlite+aiosqlite:///{db}"
    _alembic(url, "upgrade", PRIOR)
    user_id = uuid.uuid4().hex
    now = "2026-12-02 00:00:00"
    con = sqlite3.connect(db)
    con.execute(
        "INSERT INTO users (id, issuer, provider_sub, provider_roles, first_seen_at, last_seen_at)"
        " VALUES (?, 'https://idp', 'u1', '[]', ?, ?)",
        (user_id, now, now),
    )
    con.execute(
        "INSERT INTO user_roles (id, user_id, role, granted_at) VALUES (?, ?, 'admin', ?)",
        (uuid.uuid4().hex, user_id, now),
    )
    con.commit()
    con.close()
    _alembic(url, "upgrade", "head")
    con = sqlite3.connect(db)
    assert con.execute("SELECT name, provider_seen_at FROM roles").fetchall() == [("admin", None)]
    con.close()
