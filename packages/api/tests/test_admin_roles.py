"""Admins manage the role catalog: list, create, describe and delete roles."""

import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import StaticPool
from sqlmodel import SQLModel
from sqlmodel.ext.asyncio.session import AsyncSession

from cell_explorer_api.config import Settings
from cell_explorer_api.main import create_app
from cell_explorer_api.services.roles import register_roles

BASE = "https://ce.test"
ADMIN_KEY = "admin-key"
KEY = {"Authorization": f"Bearer {ADMIN_KEY}"}


@pytest_asyncio.fixture
async def engine():
    eng = create_async_engine("sqlite+aiosqlite://", poolclass=StaticPool)
    try:
        async with eng.begin() as conn:
            await conn.run_sync(SQLModel.metadata.create_all)
        yield eng
    finally:
        await eng.dispose()


@pytest_asyncio.fixture
async def client(engine):
    app = create_app(Settings(
        database_url="sqlite+aiosqlite://", admin_api_key=ADMIN_KEY, public_url=BASE,
        chat_required_role="chat",
    ))
    await app.state.db_engine.dispose()
    app.state.db_engine = engine
    async with AsyncClient(transport=ASGITransport(app=app), base_url=BASE) as c:
        yield c


async def _names(client) -> list[str]:
    resp = await client.get("/api/admin/roles", headers=KEY)
    assert resp.status_code == 200, resp.text
    return [r["name"] for r in resp.json()["roles"]]


async def test_roles_crud_round_trip(client):
    resp = await client.post("/api/admin/roles", json={"name": "lab-crc", "description": "CRC lab"}, headers=KEY)
    assert resp.status_code == 201, resp.text
    assert resp.json()["name"] == "lab-crc"
    assert resp.json()["sources"] == ["app"]
    assert resp.json()["provider_last_seen_at"] is None
    assert "lab-crc" in await _names(client)

    resp = await client.put("/api/admin/roles/lab-crc", json={"description": "new"}, headers=KEY)
    assert resp.status_code == 200
    assert resp.json()["description"] == "new"

    assert (await client.delete("/api/admin/roles/lab-crc", headers=KEY)).status_code == 204
    assert "lab-crc" not in await _names(client)


async def test_roles_errors(client):
    assert (await client.post("/api/admin/roles", json={"name": "bad name!"}, headers=KEY)).status_code == 422
    too_long = {"name": "ok", "description": "x" * 501}
    assert (await client.post("/api/admin/roles", json=too_long, headers=KEY)).status_code == 422
    assert (await client.post("/api/admin/roles", json={"name": "dup"}, headers=KEY)).status_code == 201
    assert (await client.post("/api/admin/roles", json={"name": "dup"}, headers=KEY)).status_code == 409
    assert (await client.put("/api/admin/roles/nope", json={"description": "x"}, headers=KEY)).status_code == 404
    assert (await client.delete("/api/admin/roles/nope", headers=KEY)).status_code == 404
    await _names(client)  # registers admin
    resp = await client.delete("/api/admin/roles/admin", headers=KEY)
    assert resp.status_code == 409
    assert resp.json() == {"detail": "admin can't be deleted"}


async def test_roles_require_admin(client):
    assert (await client.get("/api/admin/roles")).status_code in (401, 403)
    assert (await client.post("/api/admin/roles", json={"name": "x"})).status_code in (401, 403)
    assert (await client.delete("/api/admin/roles/x")).status_code in (401, 403)


async def test_role_paths_accept_escaped_names(engine, client):
    async with AsyncSession(engine) as db:
        await register_roles(db, ["realm/role x"])
    url = "/api/admin/roles/realm%2Frole%20x"
    assert (await client.put(url, json={"description": "d"}, headers=KEY)).status_code == 200
    assert (await client.delete(url, headers=KEY)).status_code == 204


async def test_list_items_carry_sources_and_last_seen(client):
    resp = await client.get("/api/admin/roles", headers=KEY)
    admin = next(r for r in resp.json()["roles"] if r["name"] == "admin")
    assert admin["sources"] == ["app"]
    assert "provider_last_seen_at" in admin
