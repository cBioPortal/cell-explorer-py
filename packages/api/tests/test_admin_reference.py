"""Admin term search and reference listing."""

import pytest
import pytest_asyncio
from fastapi.testclient import TestClient
from sqlmodel import SQLModel
from sqlmodel.ext.asyncio.session import AsyncSession

from cell_explorer_api.config import Settings
from cell_explorer_api.db import create_engine
from cell_explorer_api.main import create_app
from factories import seed_reference_releases

API_KEY = "test-admin-key"
AUTH_HEADER = {"Authorization": f"Bearer {API_KEY}"}


@pytest.fixture()
def app():
    return create_app(Settings(database_url="sqlite+aiosqlite://", admin_api_key=API_KEY))


@pytest_asyncio.fixture()
async def seeded_app(app):
    engine = create_engine("sqlite+aiosqlite://")
    async with engine.begin() as conn:
        await conn.run_sync(SQLModel.metadata.create_all)
    async with AsyncSession(engine, expire_on_commit=False) as session:
        await seed_reference_releases(session)
        await session.commit()
    app.state.db_engine = engine
    return app


def test_terms_requires_admin(seeded_app):
    res = TestClient(seeded_app).get("/api/admin/terms", params={"field": "cell_type", "q": "T cell"})
    assert res.status_code in (401, 403)


def test_terms_returns_results(seeded_app):
    res = TestClient(seeded_app).get(
        "/api/admin/terms", params={"field": "cell_type", "q": "T cell"}, headers=AUTH_HEADER
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["field"] == "cell_type"
    assert body["results"][0] == {
        "term_id": "CL:0000084", "label": "T cell", "ontology": "CL", "matched": None,
    }


def test_terms_unknown_field_404(seeded_app):
    res = TestClient(seeded_app).get(
        "/api/admin/terms", params={"field": "is_primary", "q": "abc"}, headers=AUTH_HEADER
    )
    assert res.status_code == 404
    assert res.json()["detail"] == "Field 'is_primary' has no ontology"


def test_terms_short_query_422(seeded_app):
    res = TestClient(seeded_app).get(
        "/api/admin/terms", params={"field": "cell_type", "q": " a "}, headers=AUTH_HEADER
    )
    assert res.status_code == 422


def test_reference_lists_releases_and_fields(seeded_app):
    res = TestClient(seeded_app).get("/api/admin/reference", headers=AUTH_HEADER)
    assert res.status_code == 200, res.text
    body = res.json()
    assert len(body["releases"]) == 10
    assert set(body["releases"][0]) == {"kind", "name", "organism", "version", "active"}
    keys = [(r["kind"], r["name"], r["organism"]) for r in body["releases"]]
    # NULL organism sorts first within a (kind, name), on every database
    assert keys == sorted(keys, key=lambda k: (k[0], k[1], k[2] is not None, k[2] or ""))
    assert any(k[2] is None for k in keys)
    assert len(body["fields"]) == 8
    cell_type = next(f for f in body["fields"] if f["field"] == "cell_type")
    assert cell_type == {
        "field": "cell_type", "ontologies": ["CL"], "root": "CL:0000000",
        "only": [], "extra": [], "placeholders": ["unknown"],
    }


@pytest.mark.parametrize("limit", [0, 51])
def test_terms_limit_bounds_422(seeded_app, limit):
    res = TestClient(seeded_app).get(
        "/api/admin/terms", params={"field": "cell_type", "q": "T cell", "limit": limit},
        headers=AUTH_HEADER,
    )
    assert res.status_code == 422


def test_terms_without_field_searches_all(seeded_app):
    client = TestClient(seeded_app)
    res = client.get("/api/admin/terms", params={"q": "T cell"}, headers=AUTH_HEADER)
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["field"] is None
    assert body["results"][0] == {
        "term_id": "CL:0000084", "label": "T cell", "ontology": "CL", "matched": None,
    }
    ids = [r["term_id"] for r in body["results"]]
    assert len(ids) == len(set(ids))
    res = client.get("/api/admin/terms", params={"q": "human"}, headers=AUTH_HEADER)
    assert res.status_code == 200, res.text
    assert "NCBITaxon:9606" in [r["term_id"] for r in res.json()["results"]]


def test_terms_ontology_search(seeded_app):
    res = TestClient(seeded_app).get(
        "/api/admin/terms", params={"ontology": "PATO", "q": "PATO:0000383"}, headers=AUTH_HEADER
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["field"] is None
    assert body["results"][0]["term_id"] == "PATO:0000383"
    assert body["results"][0]["fields"] == ["sex"]


def test_terms_field_and_ontology_422(seeded_app):
    res = TestClient(seeded_app).get(
        "/api/admin/terms", params={"field": "sex", "ontology": "PATO", "q": "male"},
        headers=AUTH_HEADER,
    )
    assert res.status_code == 422


def test_terms_unknown_ontology_404(seeded_app):
    res = TestClient(seeded_app).get(
        "/api/admin/terms", params={"ontology": "NOPE", "q": "male"}, headers=AUTH_HEADER
    )
    assert res.status_code == 404


def test_term_detail_route(seeded_app):
    c = TestClient(seeded_app)
    res = c.get("/api/admin/terms/CL:0000084", headers=AUTH_HEADER)
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["label"] == "T cell" and body["ontology"] == "CL"
    assert c.get("/api/admin/terms/BRCA", headers=AUTH_HEADER).status_code == 200
    assert c.get("/api/admin/terms/CL:9999999", headers=AUTH_HEADER).status_code == 404
    assert c.get("/api/admin/terms/CL:0000084").status_code in (401, 403)
