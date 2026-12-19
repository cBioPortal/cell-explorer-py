"""Admin fields API: list, create custom fields, edit labels and names."""

import pytest
import pytest_asyncio
from fastapi.testclient import TestClient
from sqlmodel import SQLModel, select
from sqlmodel.ext.asyncio.session import AsyncSession

from cell_explorer_api.config import Settings
from cell_explorer_api.db import create_engine
from cell_explorer_api.db.models import (
    Dataset, DatasetFieldBinding, DatasetStore, Datasource, DatasourceType, Field, utcnow,
)
from cell_explorer_api.main import create_app
from cell_explorer_api.services.fields import (
    load_all_bindings, load_bindings, load_bindings_for_stores, load_store_bindings,
)
from factories import make_dataset, seed_reference_releases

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
        await seed_reference_releases(session)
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


NEW = {"key": "grade", "label": "Grade", "canonical": "grade", "suggested": ["tumor_grade"]}


def _keys(res):
    return [f["key"] for f in res.json()["fields"]]


def test_list_puts_filters_first(client):
    res = client.get("/api/admin/fields", headers=AUTH)
    assert res.status_code == 200
    assert _keys(res) == ["tissue", "cell_type", "disease", "assay", "cancer_type",
                          "development_stage", "donor_id", "is_primary", "organism", "sample_id", "sex"]
    first = res.json()["fields"][0]
    assert first == {
        "key": "tissue", "label": "Tissue", "kind": "schema", "canonical": "tissue",
        "suggested": ["organ", "tissue_site"], "description": None,
        "filter": {"order": 10, "enabled": True},
        "ontologies": ["UBERON"], "release": first["release"],
        "has_terms": True, "placeholders": ["unknown"],
    }
    assert first["release"].startswith("UBERON ")
    assert res.json()["fields"][-1]["filter"] is None


def test_endpoints_require_admin(client):
    assert client.get("/api/admin/fields").status_code in (401, 403)
    assert client.post("/api/admin/fields", json=NEW).status_code in (401, 403)
    assert client.put("/api/admin/fields/tissue", json={"label": "X"}).status_code in (401, 403)


def test_create_custom_field(client):
    res = client.post("/api/admin/fields", json={**NEW, "description": "Tumour grade"}, headers=AUTH)
    assert res.status_code == 201, res.text
    assert res.json() == {**NEW, "kind": "custom", "description": "Tumour grade", "filter": None,
                           "ontologies": [], "release": None, "has_terms": False, "placeholders": []}
    assert "grade" in _keys(client.get("/api/admin/fields", headers=AUTH))
    assert "grade" not in [f["key"] for f in client.get("/api/filters").json()["filters"]]


def test_duplicate_key_409(client):
    res = client.post("/api/admin/fields", headers=AUTH,
                      json={**NEW, "key": "sex", "canonical": "zzz", "suggested": []})
    assert res.status_code == 409
    assert res.json()["detail"] == "key already exists: sex"


@pytest.mark.parametrize("key", ["", "Grade", "1grade", "gr ade", "gr-ade", "a" * 41])
def test_invalid_key(client, key):
    res = client.post("/api/admin/fields", headers=AUTH, json={**NEW, "key": key})
    assert res.status_code == 422
    assert res.json()["detail"] == "invalid key"


@pytest.mark.parametrize("key", ["order", "q", "tab"])
def test_reserved_key(client, key):
    res = client.post("/api/admin/fields", headers=AUTH,
                      json={**NEW, "key": key, "canonical": "zzz", "suggested": []})
    assert res.status_code == 422
    assert res.json()["detail"] == f"reserved key: {key}"


@pytest.mark.parametrize("label", ["", "   ", "x" * 61])
def test_label_required_and_bounded(client, label):
    assert client.post("/api/admin/fields", headers=AUTH,
                       json={**NEW, "label": label}).status_code == 422


def test_label_empty_message(client):
    res = client.post("/api/admin/fields", headers=AUTH, json={**NEW, "label": ""})
    assert res.json()["detail"] == "label is required"


def test_canonical_required(client):
    res = client.post("/api/admin/fields", headers=AUTH, json={**NEW, "canonical": " "})
    assert res.status_code == 422
    assert res.json()["detail"] == "canonical is required"


def test_canonical_clash_is_normalised(client):
    res = client.post("/api/admin/fields", headers=AUTH,
                      json={**NEW, "canonical": "Cell-Type", "suggested": []})
    assert res.status_code == 422
    assert res.json()["detail"] == "Cell-Type is already used by Cell type"


def test_canonical_clashes_with_another_fields_suggested(client):
    res = client.post("/api/admin/fields", headers=AUTH,
                      json={**NEW, "canonical": "ORGAN", "suggested": []})
    assert res.status_code == 422
    assert res.json()["detail"] == "ORGAN is already used by Tissue"


def test_canonical_clashes_with_schema_field_that_is_not_a_filter(client):
    res = client.post("/api/admin/fields", headers=AUTH,
                      json={**NEW, "key": "gender", "canonical": "sex", "suggested": []})
    assert res.status_code == 422
    assert res.json()["detail"] == "sex is already used by Sex"


def test_suggested_clashes_and_self_repeats(client):
    res = client.post("/api/admin/fields", headers=AUTH, json={**NEW, "suggested": ["Tissue"]})
    assert res.json()["detail"] == "Tissue is already used by Tissue"
    res = client.post("/api/admin/fields", headers=AUTH, json={**NEW, "suggested": ["Grade"]})
    assert res.json()["detail"] == "Grade is already used by Grade"
    res = client.post("/api/admin/fields", headers=AUTH, json={**NEW, "suggested": ["g1", "G_1"]})
    assert res.json()["detail"] == "G_1 is already used by Grade"


def test_own_canonical_repeated_as_the_same_string_object():
    from fastapi import HTTPException

    from cell_explorer_api.routes.fields import _check_names

    canonical = "grade"
    with pytest.raises(HTTPException) as exc:
        _check_names("grade", "Grade", canonical, [canonical], [])
    assert exc.value.detail == "grade is already used by Grade"


def test_update_schema_field_label_and_names(client):
    res = client.put("/api/admin/fields/sex", headers=AUTH,
                     json={"label": "Gender", "suggested": ["gender"], "description": "d"})
    assert res.status_code == 200, res.text
    body = res.json()
    assert (body["label"], body["suggested"], body["description"], body["kind"]) == (
        "Gender", ["gender"], "d", "schema")
    assert body["filter"] is None


def test_update_keeps_own_names_and_rejects_clashes(client):
    res = client.put("/api/admin/fields/tissue", headers=AUTH,
                     json={"canonical": "tissue", "suggested": ["organ", "tissue_site"]})
    assert res.status_code == 200, res.text
    res = client.put("/api/admin/fields/tissue", headers=AUTH, json={"canonical": "disease"})
    assert res.status_code == 422
    assert res.json()["detail"] == "disease is already used by Disease"


def test_editing_seeded_cell_type_is_not_blocked_by_its_own_celltype(client):
    res = client.put("/api/admin/fields/cell_type", headers=AUTH,
                     json={"suggested": ["celltype", "author_cell_type", "ct"]})
    assert res.status_code == 200, res.text


@pytest.mark.asyncio
async def test_pre_existing_collision_does_not_block_other_edits(app):
    """The migration can carry a collision over from prod data (a custom filter that
    already used `sex`); only names an edit changes are checked."""
    async with AsyncSession(app.state.db_engine) as session:
        session.add(Field(key="gender", label="Gender", kind="custom", canonical="sex",
                          suggested=["organ"]))
        await session.commit()
    client = TestClient(app)

    def put(key, body):
        return client.put(f"/api/admin/fields/{key}", headers=AUTH, json=body)

    assert put("gender", {"description": "Self-reported"}).status_code == 200
    assert put("gender", {"label": "Gender identity"}).status_code == 200
    assert put("gender", {"suggested": ["organ", "gender"]}).status_code == 200
    assert put("sex", {"description": "Biological sex"}).status_code == 200
    res = put("gender", {"canonical": "tissue"})
    assert res.status_code == 422
    assert res.json()["detail"] == "tissue is already used by Tissue"
    res = put("gender", {"suggested": ["organ", "disease"]})
    assert res.status_code == 422
    assert res.json()["detail"] == "disease is already used by Disease"


@pytest.mark.parametrize("name", ["label", "canonical", "suggested", "description"])
def test_explicit_null_is_422(client, name):
    res = client.put("/api/admin/fields/tissue", headers=AUTH, json={name: None})
    assert res.status_code == 422


def test_key_and_kind_are_immutable(client):
    res = client.put("/api/admin/fields/tissue", headers=AUTH, json={"key": "x", "kind": "custom"})
    assert res.status_code == 200
    assert (res.json()["key"], res.json()["kind"]) == ("tissue", "schema")


def test_update_unknown_404(client):
    assert client.put("/api/admin/fields/nope", headers=AUTH, json={"label": "X"}).status_code == 404


def test_concurrent_create_with_same_key_is_409(client, monkeypatch):
    from sqlalchemy import insert

    from cell_explorer_api.db.models import Field
    from cell_explorer_api.routes import fields as routes

    real = routes._all_fields

    async def racing(db):
        rows = await real(db)
        now = utcnow()
        await (await db.connection()).execute(insert(Field.__table__).values(
            key="grade", label="Other", kind="custom", canonical="other_grade", suggested=[],
            created_at=now, updated_at=now,
        ))
        return rows

    monkeypatch.setattr(routes, "_all_fields", racing)
    res = client.post("/api/admin/fields", json=NEW, headers=AUTH)
    assert res.status_code == 409, res.text


def test_list_shows_ontologies_and_release(client):
    fields = {f["key"]: f for f in client.get("/api/admin/fields", headers=AUTH).json()["fields"]}
    assert fields["cell_type"]["ontologies"] == ["CL"]
    assert fields["cell_type"]["release"].startswith("CL ")
    assert fields["disease"]["ontologies"] == ["MONDO", "PATO"]
    assert fields["disease"]["release"].startswith("MONDO ") and ", PATO " in fields["disease"]["release"]
    for key in ("is_primary", "organism"):
        assert fields[key]["ontologies"] == [] and fields[key]["release"] is None


def test_list_shows_which_fields_pick_terms(client):
    fields = {f["key"]: f for f in client.get("/api/admin/fields", headers=AUTH).json()["fields"]}
    assert (fields["organism"]["has_terms"], fields["organism"]["placeholders"]) == (True, [])
    assert (fields["is_primary"]["has_terms"], fields["is_primary"]["placeholders"]) == (True, [])
    assert fields["cancer_type"]["placeholders"] == ["unknown", "na"]
    client.post("/api/admin/fields", json=NEW, headers=AUTH)
    listed = {f["key"]: f for f in client.get("/api/admin/fields", headers=AUTH).json()["fields"]}
    assert (listed["grade"]["has_terms"], listed["grade"]["placeholders"]) == (False, [])


def test_custom_field_has_no_ontology(client):
    res = client.post("/api/admin/fields", json=NEW, headers=AUTH)
    assert res.json()["ontologies"] == [] and res.json()["release"] is None
    listed = {f["key"]: f for f in client.get("/api/admin/fields", headers=AUTH).json()["fields"]}
    assert listed["grade"]["ontologies"] == [] and listed["grade"]["release"] is None


@pytest.mark.asyncio
async def test_load_bindings_reads_the_active_store(app):
    """The dataset's links are its active store's; each store keeps its own rows."""
    async with AsyncSession(app.state.db_engine, expire_on_commit=False) as session:
        dataset = (await session.exec(select(Dataset).where(Dataset.slug == "d"))).one()
        active = (await session.exec(
            select(DatasetStore).where(DatasetStore.dataset_id == dataset.id))).one()
        inactive = DatasetStore(dataset_id=dataset.id, datasource_id=active.datasource_id,
                                path="d-v2.zarr", version=2)
        session.add(inactive)
        await session.flush()
        session.add(DatasetFieldBinding(store_id=active.id, field_key="cell_type", source_column="a"))
        session.add(DatasetFieldBinding(store_id=inactive.id, field_key="cell_type", source_column="b"))
        await session.commit()

        assert await load_bindings(session, dataset.id) == {"cell_type": ("a", None)}
        assert await load_all_bindings(session, [dataset.id]) == {
            dataset.id: {"cell_type": ("a", None)}}
        assert await load_store_bindings(session, inactive.id) == {"cell_type": ("b", None)}
        assert await load_bindings_for_stores(session, [active.id, inactive.id]) == {
            active.id: {"cell_type": ("a", None)},
            inactive.id: {"cell_type": ("b", None)},
        }
