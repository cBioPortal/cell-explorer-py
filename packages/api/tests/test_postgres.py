"""The catalog and chat tables on Postgres, migrated by Alembic.

The rest of the suite runs on in-memory SQLite, which accepts values Postgres
rejects. Runs only when TEST_POSTGRES_URL points at an empty, disposable
database, e.g. postgresql+asyncpg://cell_explorer:test@localhost:5432/cell_explorer.
Every run drops and recreates its public schema.
"""

import asyncio
import os
import subprocess
import sys
import uuid
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import create_async_engine
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from cell_explorer_api.config import Settings
from cell_explorer_api.db import create_engine
from cell_explorer_api.db.copy_to_postgres import CopyError, copy
from cell_explorer_api.db.models import (
    ReferenceRelease,
    OntologyTerm,
    TermAncestor,
    ChatFeedback,
    ChatMessageRow,
    ChatThread,
    Collection,
    Dataset,
    DatasetFieldBinding,
    DatasetLineage,
    DatasetStore,
    DatasetStoreMetadata,
    Datasource,
    DatasourceType,
    Field,
    Filter,
)
from cell_explorer_api.db.user_models import UserAccount, UserAudit, UserRole
from cell_explorer_api.main import create_app
from cell_explorer_api.reference.terms import ensure_terms
from cell_explorer_api.services.dataset_stores import activate_store, add_store, get_active_store
from factories import make_dataset

POSTGRES_URL = os.environ.get("TEST_POSTGRES_URL")
pytestmark = pytest.mark.skipif(not POSTGRES_URL, reason="TEST_POSTGRES_URL not set")

API_ROOT = Path(__file__).resolve().parents[1]
API_KEY = "test-admin-key"
AUTH_HEADER = {"Authorization": f"Bearer {API_KEY}"}


async def _reset_schema(url: str) -> None:
    engine = create_engine(url)
    async with engine.begin() as conn:
        await conn.execute(text("DROP SCHEMA public CASCADE"))
        await conn.execute(text("CREATE SCHEMA public"))
    await engine.dispose()


def _upgrade(url: str) -> None:
    subprocess.run(
        [sys.executable, "-m", "alembic", "-c", "alembic.ini", "upgrade", "head"],
        cwd=API_ROOT,
        env={**os.environ, "DATABASE_URL": url},
        check=True,
    )


@pytest.fixture()
def migrated_url() -> str:
    """An empty database migrated to head the way the image does on boot."""
    asyncio.run(_reset_schema(POSTGRES_URL))
    _upgrade(POSTGRES_URL)
    return POSTGRES_URL


@pytest.fixture()
def sqlite_url(tmp_path) -> str:
    """An empty SQLite catalog migrated to head, like a deployment's data volume."""
    url = f"sqlite+aiosqlite:///{tmp_path / 'cell_explorer.db'}"
    _upgrade(url)
    return url


def test_admin_catalog_round_trip(migrated_url):
    app = create_app(Settings(database_url=migrated_url, admin_api_key=API_KEY))
    with TestClient(app) as client:
        r = client.post(
            "/api/admin/datasources",
            json={"name": "CDN", "type": "s3_cloudfront", "base_url": "https://cdn.example.com"},
            headers=AUTH_HEADER,
        )
        assert r.status_code == 201, r.text
        datasource_id = r.json()["id"]
        r = client.put(
            f"/api/admin/datasources/{datasource_id}",
            json={"name": "CDN renamed"},
            headers=AUTH_HEADER,
        )
        assert r.status_code == 200, r.text

        r = client.post(
            "/api/admin/collections",
            json={"name": "Atlas", "slug": "atlas"},
            headers=AUTH_HEADER,
        )
        assert r.status_code == 201, r.text
        collection_id = r.json()["id"]
        r = client.put(
            "/api/admin/collections/atlas",
            json={"description": "Updated"},
            headers=AUTH_HEADER,
        )
        assert r.status_code == 200, r.text

        r = client.post(
            "/api/admin/datasets",
            json={
                "datasource_id": datasource_id,
                "collection_id": collection_id,
                "name": "Public Atlas",
                "slug": "public-atlas",
                "path": "datasets/public.zarr",
                "is_public": True,
                "required_roles": ["lab-a"],
                "default_view": {"pointSize": 3},
            },
            headers=AUTH_HEADER,
        )
        assert r.status_code == 201, r.text
        r = client.put(
            "/api/admin/datasets/public-atlas",
            json={"name": "Public Atlas v2", "chat_enabled": True},
            headers=AUTH_HEADER,
        )
        assert r.status_code == 200, r.text

        r = client.post(
            "/api/admin/datasets",
            json={
                "datasource_id": datasource_id,
                "name": "Duplicate",
                "slug": "public-atlas",
                "path": "datasets/dup.zarr",
            },
            headers=AUTH_HEADER,
        )
        assert r.status_code == 409, "unique slug enforced"

        datasets = {d["slug"]: d for d in client.get("/api/datasets").json()["datasets"]}
        assert datasets["public-atlas"]["name"] == "Public Atlas v2"
        assert [c["slug"] for c in client.get("/api/collections").json()["collections"]] == ["atlas"]

        # Deleting the collection orphans its dataset rather than deleting it.
        assert client.delete("/api/admin/collections/atlas", headers=AUTH_HEADER).status_code == 204
        assert client.get("/api/datasets/public-atlas").status_code == 200
        assert client.delete("/api/admin/datasets/public-atlas", headers=AUTH_HEADER).status_code == 204
        assert client.get("/api/datasets/public-atlas").status_code == 404


async def test_chat_and_metadata_rows(migrated_url):
    engine = create_engine(migrated_url)
    try:
        async with AsyncSession(engine, expire_on_commit=False) as session:
            ds = Datasource(name="CDN", type=DatasourceType.S3_CLOUDFRONT, base_url="https://cdn")
            session.add(ds)
            await session.flush()
            dataset = await make_dataset(
                session, datasource=ds, name="A", slug="a", path="a.zarr",
                metadata=dict(
                    status="ok", n_obs=10,
                    obs_facets={"cell_type": {"dtype": "categorical", "cardinality": 3}},
                ),
            )
            thread = ChatThread(user_sub="user-1", dataset_id=dataset.id, title="t")
            session.add(thread)
            await session.flush()
            message = ChatMessageRow(thread_id=thread.id, role="assistant", content="hi")
            session.add(message)
            await session.flush()
            session.add(ChatFeedback(message_id=message.id, user_sub="user-1", rating="up"))
            await session.commit()

        async with AsyncSession(engine) as session:
            meta = (await session.exec(select(DatasetStoreMetadata))).one()
            assert meta.obs_facets["cell_type"]["cardinality"] == 3

            session.add(ChatFeedback(message_id=message.id, user_sub="user-1", rating="down"))
            with pytest.raises(IntegrityError):
                await session.commit()
            await session.rollback()

            # Deleting a dataset cascades to its metadata and its whole chat history.
            await session.delete(await session.get(Dataset, dataset.id))
            await session.commit()
            for model in (DatasetStoreMetadata, ChatThread, ChatMessageRow, ChatFeedback):
                assert (await session.exec(select(model))).all() == [], model.__name__
    finally:
        await engine.dispose()


async def test_activate_store_switch_keeps_one_active(migrated_url):
    engine = create_engine(migrated_url)

    async def active_paths():
        async with AsyncSession(engine) as session:
            rows = await session.exec(
                select(DatasetStore.path).where(DatasetStore.is_active == True)  # noqa: E712
            )
            return rows.all()

    try:
        async with AsyncSession(engine, expire_on_commit=False) as session:
            ds = Datasource(name="CDN", type=DatasourceType.S3_CLOUDFRONT, base_url="https://cdn")
            session.add(ds)
            await session.flush()
            dataset = await make_dataset(session, datasource=ds, slug="a", path="a.zarr")
            original = await get_active_store(session, dataset.id)
            v2 = await add_store(session, dataset, datasource_id=ds.id, path="a-v2.zarr")
            v3 = await add_store(session, dataset, datasource_id=ds.id, path="a-v3.zarr")
            await session.commit()

        async with AsyncSession(engine) as session:
            await activate_store(
                session, await session.get(Dataset, dataset.id), await session.get(DatasetStore, v2.id)
            )
            await session.commit()
        assert await active_paths() == ["a-v2.zarr"]

        # Two concurrent switches to different stores: the second waits on the
        # first's row lock, then the one-active index refuses it.
        first, second = AsyncSession(engine), AsyncSession(engine)
        try:
            await activate_store(
                first, await first.get(Dataset, dataset.id), await first.get(DatasetStore, v3.id)
            )
            racing = asyncio.create_task(
                activate_store(
                    second,
                    await second.get(Dataset, dataset.id),
                    await second.get(DatasetStore, original.id),
                )
            )
            await asyncio.sleep(0.5)
            assert not racing.done(), "the second switch should wait on the first"
            await first.commit()
            with pytest.raises(IntegrityError):
                await racing
            await second.rollback()
        finally:
            await first.close()
            await second.close()
        assert await active_paths() == ["a-v3.zarr"]
    finally:
        await engine.dispose()


async def test_copy_from_sqlite(sqlite_url, migrated_url):
    source = create_engine(sqlite_url)
    try:
        async with AsyncSession(source, expire_on_commit=False) as session:
            ds = Datasource(name="CDN", type=DatasourceType.HTTP_TOKEN, base_url="https://cdn")
            collection = Collection(name="Atlas", slug="atlas")
            session.add_all([ds, collection])
            await session.flush()
            dataset = await make_dataset(
                session, datasource=ds, collection_id=collection.id, name="A", slug="a",
                path="a.zarr", required_roles=["lab-a"], default_view={"pointSize": 3},
                prompt_addendum="x" * 5000,
                metadata=dict(
                    status="ok", n_obs=10, obs_columns=["cell_type"],
                    obs_facets={"cell_type": {"dtype": "categorical", "cardinality": 3}},
                ),
            )
            # A derived dataset (no store) so the lineage table is copied too.
            subset = Dataset(datasource_id=ds.id, name="A subset", slug="a-subset", path="a-sub.zarr",
                             primary_status="derived")
            session.add(subset)
            await session.flush()
            session.add(DatasetLineage(dataset_id=subset.id, derived_from_dataset_id=dataset.id))
            thread = ChatThread(user_sub="user-1", dataset_id=dataset.id, title="t")
            session.add(thread)
            await session.flush()
            message = ChatMessageRow(thread_id=thread.id, role="assistant", content="hi ✓")
            session.add(message)
            await session.flush()
            session.add(ChatFeedback(message_id=message.id, user_sub="user-1", rating="up"))
            # Admin edits to the migration-seeded filters replace the target's seed.
            tissue = await session.get(Field, "tissue")
            tissue.label = "Organ site"
            session.add(tissue)
            session.add(Field(key="grade", label="Grade", kind="custom", canonical="grade"))
            await session.flush()
            session.add(Filter(key="grade", order=50))
            store = await get_active_store(session, dataset.id)
            binding = DatasetFieldBinding(store_id=store.id, field_key="grade", constant="G1")
            session.add(binding)
            user = UserAccount(issuer="https://idp", provider_sub="user-1", provider_roles=["lab-a"])
            session.add(user)
            await session.flush()
            session.add(UserRole(user_id=user.id, role="admin"))
            session.add(UserAudit(action="grant_role", target_user_id=user.id, detail={"role": "admin"}))
            # An extra release (explicit id) and a loaded term, so both copy and the sequence matter.
            session.add(ReferenceRelease(
                id=11, kind="ontology", name="CL", version="v-old", active=False,
            ))
            await session.flush()
            await ensure_terms(session, "OncoTree", ["HGSOC"])
            await session.commit()
    finally:
        await source.dispose()

    counts = await copy(sqlite_url, migrated_url)
    assert counts == {
        "datasources": 1, "collections": 1, "datasets": 2, "dataset_lineage": 1,
        "dataset_stores": 1, "dataset_store_metadata": 1,
        "chat_threads": 1, "chat_messages": 1, "chat_feedback": 1, "chat_usage": 0,
        "oauth_clients": 0, "mcp_resources": 0, "oauth_pending_authorizations": 0,
        "oauth_grants": 0, "oauth_codes": 0, "oauth_tokens": 0, "fields": 12, "filters": 5,
        "dataset_field_bindings": 1, "dataset_value_map": 0, "dataset_value_map_history": 0,
        "reference_releases": 11, "ontology_terms": 4, "term_ancestors": 3,
        "users": 1, "user_roles": 1, "user_audit": 1, "roles": 0,
    }

    target = create_engine(migrated_url)
    try:
        async with AsyncSession(target, expire_on_commit=False) as session:
            copied = await session.get(Dataset, dataset.id)
            assert copied.collection_id == collection.id
            assert (await get_active_store(session, dataset.id)).default_view == {"pointSize": 3}
            assert copied.created_at == dataset.created_at
            assert (await session.get(Datasource, ds.id)).type is DatasourceType.HTTP_TOKEN
            lineage = (await session.exec(select(DatasetLineage))).all()
            assert [(r.dataset_id, r.derived_from_dataset_id) for r in lineage] == [(subset.id, dataset.id)]
            assert (await session.get(Dataset, subset.id)).primary_status == "derived"
            assert (await session.get(ChatMessageRow, message.id)).content == "hi ✓"
            assert (await session.get(Field, "tissue")).label == "Organ site"
            assert (await session.get(Field, "grade")).canonical == "grade"
            assert (await session.get(DatasetFieldBinding, binding.id)).constant == "G1"
            assert (await session.get(UserAccount, user.id)).provider_roles == ["lab-a"]
            roles = (await session.exec(select(UserRole.role).where(UserRole.user_id == user.id))).all()
            assert roles == ["admin"]
            # The sequence moved past the copied ids: a new release gets 12, not a collision.
            fresh = ReferenceRelease(kind="ontology", name="CL", version="v-new", active=False)
            session.add(fresh)
            await session.commit()
            assert fresh.id == 12
    finally:
        await target.dispose()

    with pytest.raises(CopyError, match="not empty"):
        await copy(sqlite_url, migrated_url)


async def test_new_release_after_migration_gets_a_fresh_id(migrated_url):
    engine = create_engine(migrated_url)
    try:
        async with AsyncSession(engine, expire_on_commit=False) as session:
            release = ReferenceRelease(kind="ontology", name="CL", version="v-new", active=False)
            session.add(release)
            await session.commit()
            assert release.id == 11
    finally:
        await engine.dispose()


async def test_ensure_terms_survives_a_concurrent_load_of_the_same_term(migrated_url):
    """B loads a term while A has flushed it but not committed: B waits, then both commit."""
    engine = create_engine(migrated_url)
    gate = asyncio.Event()
    try:
        async def admin_a():
            async with AsyncSession(engine) as session:
                await ensure_terms(session, "CL", ["CL:0000084"])
                await gate.wait()
                await session.commit()

        async def admin_b():
            async with AsyncSession(engine) as session:
                await ensure_terms(session, "CL", ["CL:0000084"])
                await session.commit()

        async def release_a():
            await asyncio.sleep(1.5)  # B is now blocked on A's uncommitted rows
            gate.set()

        task_a = asyncio.create_task(admin_a())
        await asyncio.sleep(1.0)  # A has flushed
        task_b = asyncio.create_task(admin_b())
        await asyncio.gather(release_a(), task_a, task_b)

        async with AsyncSession(engine) as session:
            terms = (await session.exec(select(OntologyTerm.term_id))).all()
            links = (await session.exec(
                select(TermAncestor.term_id, TermAncestor.ancestor_id)
            )).all()
        assert len(terms) == len(set(terms)) and "CL:0000084" in terms
        assert len(links) == len(set(links)) and links
    finally:
        await engine.dispose()


async def test_copy_refuses_orphaned_rows(sqlite_url, migrated_url):
    # A connection without the foreign-key pragma, as old SQLite writes were.
    source = create_async_engine(sqlite_url)
    try:
        async with AsyncSession(source) as session:
            session.add(ChatThread(user_sub="user-1", dataset_id=uuid.uuid4(), title="t"))
            await session.commit()
    finally:
        await source.dispose()

    with pytest.raises(CopyError, match="chat_threads.dataset_id: 1 row"):
        await copy(sqlite_url, migrated_url)


def test_chat_limits_count_concurrent_requests_exactly(migrated_url):
    """Signed-out chat limits under parallel requests: exact counts, no errors."""
    from datetime import datetime, timezone

    from cell_explorer_api.db.models import ChatUsage
    from cell_explorer_api.services.chat_limits import DAILY_LIMIT_MESSAGE, check_and_count

    settings = Settings(anon_chat_per_visitor_per_hour=1000, anon_chat_per_ip_per_hour=1000, anon_chat_per_day=10)
    now = datetime(2026, 11, 15, 12, 5, tzinfo=timezone.utc)

    async def _go():
        engine = create_engine(migrated_url)

        async def one(i):
            async with AsyncSession(engine) as session:
                return await check_and_count(session, anon_id=f"v{i}", ip="9.9.9.9", now=now, settings=settings)

        results = await asyncio.gather(*(one(i) for i in range(20)))
        async with AsyncSession(engine) as session:
            day = (await session.exec(select(ChatUsage).where(ChatUsage.kind == "day"))).one()
        await engine.dispose()
        return results, day.count

    results, day_count = asyncio.run(_go())
    assert results.count(None) == 10
    assert results.count(DAILY_LIMIT_MESSAGE) == 10
    assert day_count == 10


async def test_value_map_on_postgres(migrated_url):
    """Suggest (in SAVEPOINTs), insert and upsert, the view (tuple IN), history (row_number,
    count(distinct) in a CASE), undo and restore: the value map's SQL on Postgres."""
    from datetime import timedelta

    from cell_explorer_api.db.models import DatasetValueMap, DatasetValueMapHistory, utcnow
    from cell_explorer_api.services.fields import load_bindings, load_fields, resolve_for_dataset
    from cell_explorer_api.services.metadata_harvest import suggest_on_activation
    from cell_explorer_api.services.value_map.store import (
        Change, apply_changes, apply_suggestions, restore_as_of, undo_batch,
    )
    from cell_explorer_api.services.value_map.view import build_value_map, list_batches

    engine = create_engine(migrated_url)
    try:
        async with AsyncSession(engine, expire_on_commit=False) as s:
            source = Datasource(name="CDN", type=DatasourceType.S3_CLOUDFRONT, base_url="https://cdn")
            s.add(source)
            await s.flush()
            dataset = await make_dataset(s, datasource=source, slug="vm", metadata=dict(
                status="ok", n_obs=120, obs_columns=["cell_type"],
                obs_facets={"cell_type": {"dtype": "categorical", "cardinality": 3,
                                          "values": ["T", "B", "NK"]}},
                value_facts={"cell_type": {
                    "values": ["T", "B", "NK"], "counts": {"T": 40, "B": 40, "NK": 40},
                    "id_pairs": {"T": ["CL:0000084"]}, "id_column": "cell_type_ontology_term_id"}},
            ))
            s.add(DatasetFieldBinding(  # the IDs column an administrator set
                store_id=(await s.exec(select(DatasetStoreMetadata))).one().store_id,
                field_key="cell_type", source_column="cell_type",
                id_column="cell_type_ontology_term_id"))
            await s.commit()
            start = utcnow() - timedelta(seconds=1)
            meta = (await s.exec(select(DatasetStoreMetadata))).one()

            await suggest_on_activation(s, dataset, meta)
            await s.commit()
            entries = {e.source_value: e for e in (await s.exec(select(DatasetValueMap))).all()}
            assert (entries["T"].target, entries["T"].suggestion_source) == ("CL:0000084", "file_ids")
            assert entries["B"].target == "CL:0000236" and entries["B"].status == "suggested"

            # apply_suggestions again: nothing better to write
            _, n = await apply_suggestions(s, dataset.id, "cell_type", ["T", "B"], None, actor="system")
            assert n == 0

            # upsert of an existing row and insert of a new one, one batch
            _, applied = await apply_changes(s, dataset.id, [
                Change("cell_type", "T", "CL:0000084", "confirmed"),
                Change("cell_type", "gone", "unknown", "confirmed"),
            ], actor="a", action="set")
            assert len(applied) == 2
            # a mixed batch: a set and a clear under one id
            mixed = uuid.uuid4()
            await apply_changes(s, dataset.id, [Change("cell_type", "B", "CL:0000623", "confirmed")],
                                actor="a", action="set", batch_id=mixed)
            await apply_changes(s, dataset.id, [Change("cell_type", "gone", None, None)],
                                actor="a", action="clear", batch_id=mixed)
            await s.commit()

        async with AsyncSession(engine, expire_on_commit=False) as s:  # a new request
            meta = (await s.exec(select(DatasetStoreMetadata))).one()
            batches = await list_batches(s, dataset.id, limit=10, before=None)
            assert [(b.action, b.count) for b in batches][:2] == [("mixed", 2), ("set", 2)]
            assert batches[-1].action == "suggest" and batches[0].field_keys == ["cell_type"]
            assert [r.value for r in batches[0].rows] == ["B", "gone"]
            older = await list_batches(s, dataset.id, limit=10, before=batches[0].at)
            assert [b.batch_id for b in older] == [b.batch_id for b in batches[1:]]

            fields = await load_fields(s)
            resolved = resolve_for_dataset(meta, await load_bindings(s, dataset.id), fields)
            view = await build_value_map(s, dataset.id, meta, resolved, fields)
            ct = next(f for f in view.fields if f.field == "cell_type")
            rows = {r.value: r for r in ct.values}
            assert (rows["T"].entry.label, rows["T"].entry.status) == ("T cell", "confirmed")
            assert rows["B"].entry.target == "CL:0000623" and rows["B"].cells == 40
            assert ct.orphaned == [] and ct.counts.mapped == 2

        async with AsyncSession(engine, expire_on_commit=False) as s:
            undo, skipped = await undo_batch(s, dataset.id, mixed, actor="u")
            await s.commit()
            assert undo is not None and skipped == []
            entries = {e.source_value: (e.target, e.status)
                       for e in (await s.exec(select(DatasetValueMap)
                                              .execution_options(populate_existing=True))).all()}
            assert entries["B"] == ("CL:0000236", "suggested") and entries["gone"] == ("unknown", "confirmed")

            restored, skipped = await restore_as_of(s, dataset.id, start, actor="r")
            await s.commit()
            assert restored is not None and skipped == []
            assert (await s.exec(select(DatasetValueMap))).all() == []
            actions = {h.action for h in (await s.exec(select(DatasetValueMapHistory))).all()}
            assert actions == {"suggest", "set", "clear", "undo", "restore"}
    finally:
        await engine.dispose()
