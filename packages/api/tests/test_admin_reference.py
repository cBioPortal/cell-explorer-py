"""Admin term search and reference listing."""

import pytest
import pytest_asyncio
from fastapi.testclient import TestClient
from sqlmodel import SQLModel, select
from sqlmodel.ext.asyncio.session import AsyncSession

from cell_explorer_api.config import Settings
from cell_explorer_api.db import create_engine
from cell_explorer_api.db.models import (
    DatasetValueMap,
    Datasource,
    DatasourceType,
    ReferenceRelease,
)
from cell_explorer_api.main import create_app
from factories import count_queries, make_dataset, seed_reference_releases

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
    res = c.get("/api/admin/terms/MDS%2FMPN", headers=AUTH_HEADER)
    assert res.status_code == 200, res.text
    assert res.json()["term_id"] == "MDS/MPN"
    assert c.get("/api/admin/terms/NOPE%2FNOPE", headers=AUTH_HEADER).status_code == 404
    assert c.get("/api/admin/terms/CL:0000084").status_code in (401, 403)


async def _add_entries(app, specs, datasets=1, tag="a"):
    """specs: (ontology | None, target, status, older). One dataset per `datasets`, each with every spec."""
    async with AsyncSession(app.state.db_engine, expire_on_commit=False) as s:
        ds = Datasource(name=f"CDN-{tag}", type=DatasourceType.S3_CLOUDFRONT, base_url="https://cdn.example.com")
        s.add(ds)
        await s.flush()
        old = {}
        for n in range(datasets):
            d = await make_dataset(s, datasource=ds, slug=f"{tag}{n}")
            for i, (ontology, target, status, older) in enumerate(specs):
                rel_id = None
                if ontology is not None:
                    rel = (await s.exec(select(ReferenceRelease).where(
                        ReferenceRelease.name == ontology, ReferenceRelease.active == True))).one()
                    if older:
                        if ontology not in old:
                            old[ontology] = ReferenceRelease(
                                kind="ontology", name=ontology, version="old", active=False)
                            s.add(old[ontology])
                            await s.flush()
                        rel = old[ontology]
                    rel_id = rel.id
                s.add(DatasetValueMap(
                    dataset_id=d.id, field_key="f", source_value=f"v{i}", target=target,
                    status=status, release_id=rel_id, updated_by="t"))
        await s.commit()


def _sources(app):
    res = TestClient(app).get("/api/admin/reference", headers=AUTH_HEADER)
    assert res.status_code == 200, res.text
    return res.json()["sources"]


def test_sources_list_every_reference(seeded_app):
    sources = _sources(seeded_app)
    assert len(sources) == 11
    keys = [(s["name"], s["organism"]) for s in sources]
    assert ("NCBITaxon", None) in keys
    assert ("GENCODE", "human") in keys and ("GENCODE", "mouse") in keys
    ncbi = next(s for s in sources if s["name"] == "NCBITaxon")
    assert ncbi["kind"] == "builtin" and ncbi["term_count"] == 2 and ncbi["fields"] == ["organism"]


def test_sources_provenance_from_pins(seeded_app):
    from cell_explorer_api.reference.releases import reference_file

    sources = _sources(seeded_app)
    cl = next(s for s in sources if s["name"] == "CL")
    pin = reference_file("ontology", "CL")
    for key in ("full_name", "publisher", "version", "licence", "licence_url", "download_url",
                "download_sha256", "built", "term_count", "term_url", "kind", "organism"):
        assert cl[key] == getattr(pin, key), key
    assert cl["mappings"] == {"confirmed": 0, "suggested": 0}


def test_sources_fields(seeded_app):
    by_name = {s["name"]: s for s in _sources(seeded_app)}
    assert by_name["PATO"]["fields"] == ["disease", "sex"]
    assert by_name["CL"]["fields"] == ["cell_type"]
    assert by_name["OncoTree"]["fields"] == ["cancer_type"]
    assert by_name["GENCODE"]["fields"] == []


async def test_sources_counts_older_release_and_organism(seeded_app):
    await _add_entries(seeded_app, [
        ("CL", "CL:0000084", "confirmed", False),
        ("CL", "CL:0000236", "suggested", False),
        ("CL", "CL:0000066", "confirmed", True),
        (None, "NCBITaxon:9606", "confirmed", False),
        (None, "NCBITaxon:10090", "suggested", False),
        (None, "unknown", "confirmed", False),
    ])
    by_name = {s["name"]: s for s in _sources(seeded_app)}
    cl = by_name["CL"]
    assert cl["mappings"] == {"confirmed": 2, "suggested": 1}
    uses = {r["version"]: r for r in cl["releases"]}
    assert uses["old"] == {"version": "old", "active": False, "confirmed": 1, "suggested": 0}
    assert uses[cl["version"]]["active"] is True and uses[cl["version"]]["suggested"] == 1
    assert by_name["NCBITaxon"]["mappings"] == {"confirmed": 1, "suggested": 1}
    assert by_name["UBERON"]["mappings"] == {"confirmed": 0, "suggested": 0}
    assert by_name["UBERON"]["releases"] == []


async def test_sources_mapping_counts_one_query(seeded_app):
    await _add_entries(seeded_app, [("CL", "CL:0000084", "confirmed", False)], tag="a")
    with count_queries(seeded_app.state.db_engine) as small:
        _sources(seeded_app)
    await _add_entries(seeded_app, [
        ("CL", f"CL:{i}", "confirmed", i % 2 == 0) for i in range(6)
    ] + [(None, "NCBITaxon:9606", "suggested", False), ("UBERON", "UBERON:1", "suggested", False)],
        datasets=5, tag="b")
    with count_queries(seeded_app.state.db_engine) as big:
        sources = _sources(seeded_app)
    assert big["n"] == small["n"]
    assert next(s for s in sources if s["name"] == "CL")["mappings"]["confirmed"] == 31
