"""Primary or derived datasets: the admin API, lineage rules and the migration."""

import os
import sqlite3
import subprocess
import sys
import uuid
from pathlib import Path

import pytest
import pytest_asyncio
from fastapi.testclient import TestClient
from httpx import ASGITransport, AsyncClient
from sqlmodel import SQLModel
from sqlmodel.ext.asyncio.session import AsyncSession

from cell_explorer_api.config import Settings
from cell_explorer_api.db import create_engine
from cell_explorer_api.db.models import DatasetLineage, Datasource, DatasourceType
from cell_explorer_api.main import create_app
from factories import count_queries, make_dataset

API_KEY = "test-admin-key"
AUTH = {"Authorization": f"Bearer {API_KEY}"}
API_ROOT = Path(__file__).resolve().parents[1]


@pytest_asyncio.fixture()
async def client():
    app = create_app(Settings(database_url="sqlite+aiosqlite://", admin_api_key=API_KEY))
    engine = create_engine("sqlite+aiosqlite://")
    async with engine.begin() as conn:
        await conn.run_sync(SQLModel.metadata.create_all)
    async with AsyncSession(engine, expire_on_commit=False) as session:
        ds = Datasource(name="CDN", type=DatasourceType.S3_CLOUDFRONT,
                        base_url="https://cdn.example.com")
        session.add(ds)
        await session.flush()
        for slug in ("a", "b", "c"):
            await make_dataset(session, datasource=ds, slug=slug, is_public=True,
                               metadata=dict(status="ok"))
        await session.commit()
    app.state.db_engine = engine
    return TestClient(app)


def _put(client, slug, body):
    return client.put(f"/api/admin/datasets/{slug}", json=body, headers=AUTH)


def _get(client, slug):
    rows = client.get("/api/admin/datasets", headers=AUTH).json()["datasets"]
    return next(r for r in rows if r["slug"] == slug)


def test_defaults_to_primary(client):
    row = _get(client, "a")
    assert row["primary_status"] == "primary"
    assert row["derived_from"] == []


def test_set_derived_with_parents(client):
    r = _put(client, "c", {"primary_status": "derived", "derived_from": ["b", "a"]})
    assert r.status_code == 200
    assert r.json()["primary_status"] == "derived"
    assert r.json()["derived_from"] == ["a", "b"]
    assert _get(client, "c")["derived_from"] == ["a", "b"]


def test_primary_clears_parents(client):
    _put(client, "c", {"primary_status": "derived", "derived_from": ["a"]})
    r = _put(client, "c", {"primary_status": "primary"})
    assert r.status_code == 200
    assert r.json()["primary_status"] == "primary"
    assert r.json()["derived_from"] == []


def test_derived_without_parents_list_keeps_parents(client):
    _put(client, "c", {"primary_status": "derived", "derived_from": ["a"]})
    r = _put(client, "c", {"description": "x"})
    assert r.json()["derived_from"] == ["a"]


def test_self_parent_refused(client):
    r = _put(client, "a", {"primary_status": "derived", "derived_from": ["a"]})
    assert r.status_code == 422
    assert "itself" in r.json()["detail"]


def test_cycle_refused(client):
    assert _put(client, "a", {"primary_status": "derived", "derived_from": ["b"]}).status_code == 200
    r = _put(client, "b", {"primary_status": "derived", "derived_from": ["a"]})
    assert r.status_code == 422
    assert "cycle" in r.json()["detail"]


def test_indirect_cycle_refused(client):
    _put(client, "a", {"primary_status": "derived", "derived_from": ["b"]})
    _put(client, "b", {"primary_status": "derived", "derived_from": ["c"]})
    r = _put(client, "c", {"primary_status": "derived", "derived_from": ["a"]})
    assert r.status_code == 422
    assert "cycle" in r.json()["detail"]


def test_unknown_parent_refused(client):
    r = _put(client, "a", {"primary_status": "derived", "derived_from": ["nope"]})
    assert r.status_code == 422
    assert "nope" in r.json()["detail"]


def test_parents_need_derived(client):
    r = _put(client, "a", {"primary_status": "primary", "derived_from": ["b"]})
    assert r.status_code == 422


def test_failed_update_leaves_status_unchanged(client):
    _put(client, "a", {"primary_status": "derived", "derived_from": ["nope"]})
    assert _get(client, "a")["primary_status"] == "primary"


def test_parent_delete_cascades(client):
    _put(client, "a", {"primary_status": "derived", "derived_from": ["b"]})
    assert client.delete("/api/admin/datasets/b", headers=AUTH).status_code == 204
    row = _get(client, "a")
    assert row["primary_status"] == "derived"
    assert row["derived_from"] == []


def test_derived_delete_removes_lineage_rows(client):
    _put(client, "a", {"primary_status": "derived", "derived_from": ["b"]})
    assert client.delete("/api/admin/datasets/a", headers=AUTH).status_code == 204
    assert _get(client, "b")["derived_from"] == []


async def _list_with(n: int) -> tuple[list[dict], int]:
    """GET /api/admin/datasets over `n` datasets, each but the first derived from the first."""
    engine = create_engine("sqlite+aiosqlite://")
    async with engine.begin() as conn:
        await conn.run_sync(SQLModel.metadata.create_all)
    async with AsyncSession(engine, expire_on_commit=False) as session:
        ds = Datasource(name="CDN", type=DatasourceType.S3_CLOUDFRONT, base_url="https://cdn")
        session.add(ds)
        await session.flush()
        first = None
        for i in range(n):
            d = await make_dataset(session, datasource=ds, slug=f"d{i}", metadata=dict(status="ok"),
                                   primary_status="primary" if first is None else "derived")
            if first is None:
                first = d
            else:
                session.add(DatasetLineage(dataset_id=d.id, derived_from_dataset_id=first.id))
        await session.commit()
    app = create_app(Settings(database_url="sqlite+aiosqlite://", admin_api_key=API_KEY))
    app.state.db_engine = engine
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            with count_queries(engine) as counter:
                r = await c.get("/api/admin/datasets", headers=AUTH)
        assert r.status_code == 200, r.text
        return r.json()["datasets"], counter["n"]
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_list_loads_lineage_once():
    few, few_queries = await _list_with(2)
    many, many_queries = await _list_with(6)
    assert [r["derived_from"] for r in many] == [[]] + [["d0"]] * 5
    assert len(few) == 2 and many_queries == few_queries


def test_migration_sets_existing_rows_primary(tmp_path):
    db = tmp_path / "c.db"
    url = f"sqlite+aiosqlite:///{db}"

    def alembic(target):
        subprocess.run(
            [sys.executable, "-m", "alembic", "-c", "alembic.ini", "upgrade", target],
            cwd=API_ROOT, env={**os.environ, "DATABASE_URL": url}, check=True)

    alembic("a7c3e5b9d1f4")
    conn = sqlite3.connect(db)
    datasource_id = uuid.uuid4().hex
    conn.execute(
        "INSERT INTO datasources (id, name, type, base_url, created_at, updated_at) "
        "VALUES (?, 'CDN', 's3_cloudfront', 'https://x.test', datetime('now'), datetime('now'))",
        (datasource_id,))
    conn.execute(
        "INSERT INTO datasets (id, datasource_id, name, slug, path, is_public, "
        "required_roles, chat_enabled, anonymous_chat, mcp_enabled, created_at, updated_at) "
        "VALUES (?, ?, 'one', 'one', 'one.zarr', 0, '[]', 0, 0, 0, datetime('now'), datetime('now'))",
        (uuid.uuid4().hex, datasource_id))
    conn.commit()
    conn.close()

    alembic("b9d2f6a8c4e1")

    conn = sqlite3.connect(db)
    assert conn.execute("SELECT primary_status FROM datasets").fetchall() == [("primary",)]
    assert conn.execute("SELECT count(*) FROM dataset_lineage").fetchone() == (0,)
    conn.close()
