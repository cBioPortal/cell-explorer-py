"""Admin settings for priority filters, and the public filter list."""

import pytest
import pytest_asyncio
from fastapi.testclient import TestClient
from sqlmodel import SQLModel
from sqlmodel.ext.asyncio.session import AsyncSession

from cell_explorer_api.config import Settings
from cell_explorer_api.db import create_engine
from cell_explorer_api.db.models import Datasource, DatasourceType, utcnow
from cell_explorer_api.main import create_app
from factories import make_dataset

API_KEY = "test-admin-key"
AUTH = {"Authorization": f"Bearer {API_KEY}"}

FACTS = {
    "tissue": {"dtype": "categorical", "cardinality": 3, "values": ["a"]},
    "grade": {"dtype": "categorical", "cardinality": 3, "values": ["a"]},
}


@pytest_asyncio.fixture()
async def app(seed_filters):
    app = create_app(Settings(database_url="sqlite+aiosqlite://", admin_api_key=API_KEY))
    engine = create_engine("sqlite+aiosqlite://")
    async with engine.begin() as conn:
        await conn.run_sync(SQLModel.metadata.create_all)
    async with AsyncSession(engine, expire_on_commit=False) as session:
        ds = Datasource(name="CDN", type=DatasourceType.S3_CLOUDFRONT,
                        base_url="https://cdn.example.com")
        session.add(ds)
        seed_filters(session)
        await session.flush()
        await make_dataset(session, datasource=ds, slug="d", is_public=True, metadata=dict(
            n_obs=8, n_vars=3, zarr_version=3, obsm_keys=[],
            obs_columns=list(FACTS), var_columns=[], layers=[], x_dtype="float32",
            x_encoding="array", fetched_at=utcnow(), status="ok", obs_facets=FACTS,
        ))
        await session.commit()
    app.state.db_engine = engine
    return app


@pytest.fixture()
def client(app):
    return TestClient(app)


def _keys(res):
    return [f["key"] for f in res.json()["filters"]]


NEW = {"key": "grade", "label": "Grade", "canonical": "grade", "suggested": ["tumor_grade"]}


def test_admin_list_returns_all_filters_ordered(client):
    res = client.get("/api/admin/filters", headers=AUTH)
    assert res.status_code == 200
    assert _keys(res) == ["tissue", "cell_type", "disease", "assay"]
    assert res.json()["filters"][0] == {
        "key": "tissue", "label": "Tissue", "order": 10, "canonical": "tissue",
        "suggested": ["organ", "tissue_site"], "enabled": True,
    }


def test_admin_endpoints_require_admin(client):
    assert client.get("/api/admin/filters").status_code in (401, 403)
    assert client.post("/api/admin/filters", json=NEW).status_code in (401, 403)
    assert client.put("/api/admin/filters/tissue", json={"label": "X"}).status_code in (401, 403)
    assert client.put("/api/admin/filters/order", json={"keys": []}).status_code in (401, 403)


def test_add_filter(client):
    res = client.post("/api/admin/filters", json=NEW, headers=AUTH)
    assert res.status_code == 201, res.text
    assert res.json() == {**NEW, "order": 50, "enabled": True}
    assert _keys(client.get("/api/admin/filters", headers=AUTH))[-1] == "grade"


def test_added_filter_tags_dataset_column(client):
    assert client.post("/api/admin/filters", json=NEW, headers=AUTH).status_code == 201
    cols = client.get("/api/datasets/d").json()["metadata"]["obs_columns"]
    assert {c["name"]: c["facet"] for c in cols}["grade"] == "grade"


def test_update_filter(client):
    res = client.put("/api/admin/filters/tissue", headers=AUTH,
                     json={"label": "Organ", "suggested": ["site"], "canonical": "organ_x"})
    assert res.status_code == 200, res.text
    body = res.json()
    assert (body["label"], body["suggested"], body["canonical"], body["key"]) == (
        "Organ", ["site"], "organ_x", "tissue")
    assert body["order"] == 10 and body["enabled"] is True


def test_update_unknown_key_404(client):
    assert client.put("/api/admin/filters/nope", headers=AUTH,
                      json={"label": "X"}).status_code == 404


def test_toggle_off_hides_from_public_list_and_keeps_mappings(client):
    res = client.put("/api/admin/filters/assay", headers=AUTH, json={"enabled": False})
    assert res.status_code == 200 and res.json()["enabled"] is False
    pub = client.get("/api/filters")
    assert pub.status_code == 200
    assert pub.json() == {"filters": [
        {"key": "tissue", "label": "Tissue", "order": 10},
        {"key": "cell_type", "label": "Cell type", "order": 20},
        {"key": "disease", "label": "Disease", "order": 30},
    ]}
    assert _keys(client.get("/api/admin/filters", headers=AUTH))[-1] == "assay"


def test_public_list_needs_no_auth(client):
    assert client.get("/api/filters").status_code == 200


def test_cannot_turn_off_last_enabled_filter(client):
    for key in ("tissue", "cell_type", "disease"):
        assert client.put(f"/api/admin/filters/{key}", headers=AUTH,
                          json={"enabled": False}).status_code == 200
    res = client.put("/api/admin/filters/assay", headers=AUTH, json={"enabled": False})
    assert res.status_code == 422
    assert res.json()["detail"] == "at least one filter must stay on"


def test_reorder(client):
    keys = ["assay", "disease", "cell_type", "tissue"]
    res = client.put("/api/admin/filters/order", headers=AUTH, json={"keys": keys})
    assert res.status_code == 200, res.text
    assert _keys(res) == keys
    assert [f["order"] for f in res.json()["filters"]] == [10, 20, 30, 40]
    assert [f["key"] for f in client.get("/api/filters").json()["filters"]] == keys


@pytest.mark.parametrize("keys", [["tissue"], ["tissue", "tissue", "cell_type", "disease"],
                                  ["tissue", "cell_type", "disease", "assay", "x"],
                                  ["tissue", "cell_type", "disease", "nope"]])
def test_reorder_must_list_every_filter_once(client, keys):
    res = client.put("/api/admin/filters/order", headers=AUTH, json={"keys": keys})
    assert res.status_code == 422
    assert res.json()["detail"] == "order must list every filter exactly once"


@pytest.mark.parametrize("key", ["", "Grade", "1grade", "gr ade", "gr-ade", "a" * 41])
def test_invalid_key(client, key):
    res = client.post("/api/admin/filters", headers=AUTH, json={**NEW, "key": key})
    assert res.status_code == 422
    assert res.json()["detail"] == "invalid key"


@pytest.mark.parametrize("key", ["order", "q", "tab"])
def test_reserved_key(client, key):
    res = client.post("/api/admin/filters", headers=AUTH,
                      json={**NEW, "key": key, "canonical": "zzz", "suggested": []})
    assert res.status_code == 422
    assert res.json()["detail"] == f"reserved key: {key}"


def test_duplicate_key(client):
    res = client.post("/api/admin/filters", headers=AUTH,
                      json={**NEW, "key": "tissue", "canonical": "zzz", "suggested": []})
    assert res.status_code == 422
    assert res.json()["detail"] == "key already exists: tissue"


@pytest.mark.parametrize("label", ["", "   ", "x" * 61])
def test_label_required_and_bounded(client, label):
    res = client.post("/api/admin/filters", headers=AUTH, json={**NEW, "label": label})
    assert res.status_code == 422


def test_label_empty_message(client):
    res = client.post("/api/admin/filters", headers=AUTH, json={**NEW, "label": ""})
    assert res.json()["detail"] == "label is required"


def test_canonical_required(client):
    res = client.post("/api/admin/filters", headers=AUTH, json={**NEW, "canonical": " "})
    assert res.status_code == 422
    assert res.json()["detail"] == "canonical is required"


def test_canonical_clash_is_normalised(client):
    res = client.post("/api/admin/filters", headers=AUTH,
                      json={**NEW, "canonical": "Cell-Type", "suggested": []})
    assert res.status_code == 422
    assert res.json()["detail"] == "Cell-Type is already used by Cell type"


def test_canonical_clashes_with_schema_field_that_is_not_a_filter(client):
    res = client.post("/api/admin/filters", headers=AUTH,
                      json={**NEW, "key": "gender", "canonical": "sex", "suggested": []})
    assert res.status_code == 422
    assert res.json()["detail"] == "sex is already used by Sex"


def test_canonical_clashes_with_other_suggested(client):
    res = client.post("/api/admin/filters", headers=AUTH,
                      json={**NEW, "canonical": "organ", "suggested": []})
    assert res.status_code == 422
    assert res.json()["detail"] == "organ is already used by Tissue"


def test_suggested_clashes_with_other_canonical_and_suggested(client):
    res = client.post("/api/admin/filters", headers=AUTH,
                      json={**NEW, "suggested": ["Tissue"]})
    assert res.json()["detail"] == "Tissue is already used by Tissue"
    res = client.post("/api/admin/filters", headers=AUTH,
                      json={**NEW, "suggested": ["tissue site"]})
    assert res.json()["detail"] == "tissue site is already used by Tissue"


def test_suggested_equal_to_own_canonical_or_repeated(client):
    res = client.post("/api/admin/filters", headers=AUTH,
                      json={**NEW, "suggested": ["Grade"]})
    assert res.status_code == 422
    assert res.json()["detail"] == "Grade is already used by Grade"
    res = client.post("/api/admin/filters", headers=AUTH,
                      json={**NEW, "suggested": ["g1", "G_1"]})
    assert res.status_code == 422
    assert res.json()["detail"] == "G_1 is already used by Grade"


def test_clash_checks_include_turned_off_filters(client):
    client.put("/api/admin/filters/assay", headers=AUTH, json={"enabled": False})
    res = client.post("/api/admin/filters", headers=AUTH,
                      json={**NEW, "canonical": "assay", "suggested": []})
    assert res.status_code == 422
    assert res.json()["detail"] == "assay is already used by Assay"


def test_update_clash_and_own_values_allowed(client):
    res = client.put("/api/admin/filters/tissue", headers=AUTH, json={"canonical": "disease"})
    assert res.status_code == 422
    assert res.json()["detail"] == "disease is already used by Disease"
    res = client.put("/api/admin/filters/tissue", headers=AUTH,
                     json={"canonical": "tissue", "suggested": ["organ", "tissue_site"]})
    assert res.status_code == 200, res.text


def test_key_is_immutable(client):
    res = client.put("/api/admin/filters/tissue", headers=AUTH, json={"key": "other"})
    assert res.status_code == 200
    assert res.json()["key"] == "tissue"


def test_editing_seeded_cell_type_filter_is_not_blocked_by_its_own_celltype(client):
    res = client.put("/api/admin/filters/cell_type", headers=AUTH,
                     json={"suggested": ["celltype", "author_cell_type", "ct"]})
    assert res.status_code == 200, res.text


def test_own_canonical_repeated_as_the_same_string_object():
    # The self-duplicate check skips the canonical by position, not identity:
    # a suggestion that is the very same str object must still be caught.
    from fastapi import HTTPException

    from cell_explorer_api.routes.filters import _check_names

    canonical = "grade"
    with pytest.raises(HTTPException) as exc:
        _check_names("grade", "Grade", canonical, [canonical], [])
    assert exc.value.detail == "grade is already used by Grade"


def test_concurrent_add_with_same_key_is_422(client, monkeypatch):
    # Another request adds the key after this one's duplicate check, before its
    # commit: the primary key rejects the insert, reported like the check would.
    from sqlalchemy import insert

    from cell_explorer_api.db.models import Field
    from cell_explorer_api.routes import filters as routes

    real_all = routes._all

    async def racing_all(db):
        rows = await real_all(db)
        now = utcnow()
        await (await db.connection()).execute(insert(Field.__table__).values(
            key="grade", label="Other", kind="custom", canonical="other_grade", suggested=[],
            created_at=now, updated_at=now,
        ))
        return rows

    monkeypatch.setattr(routes, "_all", racing_all)
    res = client.post("/api/admin/filters", json=NEW, headers=AUTH)
    assert res.status_code == 422, res.text
    assert res.json()["detail"] == "key already exists: grade"
