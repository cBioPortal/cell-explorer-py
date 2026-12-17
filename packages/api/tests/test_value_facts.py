"""Value facts: the values, counts and id pairs a harvest records for value mapping."""

import shutil

import numpy as np
import pytest
import pytest_asyncio
import zarr
from sqlmodel import SQLModel, select
from sqlmodel.ext.asyncio.session import AsyncSession

from cell_explorer_api.db import create_engine
from cell_explorer_api.db.models import (
    DatasetFieldBinding,
    DatasetValueMap,
    Datasource,
    DatasourceType,
)
from cell_explorer_api.services.dataset_stores import add_store, get_active_store
from cell_explorer_api.services.metadata_harvest import (
    harvest_and_store,
    harvest_store_metadata,
)
from factories import make_dataset
from log_events import log_events

pytestmark = pytest.mark.asyncio(loop_scope="session")


@pytest_asyncio.fixture(loop_scope="session")
async def parts(zarr_server, seed_filters):
    engine = create_engine("sqlite+aiosqlite://")
    async with engine.begin() as conn:
        await conn.run_sync(SQLModel.metadata.create_all)
    async with AsyncSession(engine, expire_on_commit=False) as session:
        ds = Datasource(name="Fixture", type=DatasourceType.S3_CLOUDFRONT, base_url=zarr_server)
        session.add(ds)
        seed_filters(session)
        await session.flush()
        dataset = await make_dataset(
            session, datasource=ds, slug="vf", path="value_facts_v3.zarr", is_public=True
        )
        store = await get_active_store(session, dataset.id)
        yield session, dataset, store, ds
    await engine.dispose()


async def test_records_values_and_counts(parts):
    session, dataset, store, ds = parts
    row = await harvest_and_store(session, dataset, store, ds)
    assert row.status == "ok"
    ct = row.value_facts["cell_type"]
    assert sorted(ct["values"]) == ["B", "NK", "T"]
    assert ct["counts"] == {"T": 40, "B": 40, "NK": 40}
    assert ct["id_column"] is None and ct["id_pairs"] is None, "no IDs column set: no pairs"


async def test_an_ontology_id_column_is_an_ordinary_column(parts):
    session, dataset, store, ds = parts
    row = await harvest_and_store(session, dataset, store, ds)
    ids = row.value_facts["cell_type_ontology_term_id"]
    assert sorted(ids["values"]) == ["CL:1", "CL:2", "CL:3", "CL:4"]
    assert ids["counts"] is None and ids["id_pairs"] is None


async def test_big_column_has_values_only_in_value_facts(parts):
    session, dataset, store, ds = parts
    row = await harvest_and_store(session, dataset, store, ds)
    assert row.obs_facets["big"]["cardinality"] == 300
    assert row.obs_facets["big"]["values"] is None
    big = row.value_facts["big"]
    assert len(big["values"]) == 300
    # not feeding a schema field: not counted
    assert big["counts"] is None and big["id_pairs"] is None and big["id_column"] is None


async def test_missing_codes_leave_counts_none_and_status_ok(parts, zarr_fixtures, caplog):
    session, dataset, store, ds = parts
    broken = zarr_fixtures / "value_facts_nocodes_v3.zarr"
    shutil.copytree(zarr_fixtures / "value_facts_v3.zarr", broken)
    shutil.rmtree(broken / "obs" / "cell_type" / "codes")
    zarr.consolidate_metadata(str(broken))
    store.path = "value_facts_nocodes_v3.zarr"
    row = await harvest_and_store(session, dataset, store, ds)
    assert row.status == "ok"
    ct = row.value_facts["cell_type"]
    assert sorted(ct["values"]) == ["B", "NK", "T"]
    assert ct["counts"] is None and ct["id_pairs"] is None
    assert any(e["event"] == "harvest.value_counts_failed" for e in log_events(caplog))


async def test_count_columns_failure_does_not_fail_harvest(parts):
    session, dataset, store, ds = parts

    def boom(_md):
        raise RuntimeError("no bindings")

    outcome = await harvest_store_metadata(dataset, store, ds, count_columns=boom)
    assert outcome.status == "ok"
    assert outcome.metadata.value_facts["cell_type"]["counts"] is None


async def test_no_count_columns_means_no_counts(parts):
    session, dataset, store, ds = parts
    outcome = await harvest_store_metadata(dataset, store, ds)
    assert outcome.metadata.value_facts["cell_type"]["counts"] is None
    assert outcome.metadata.value_facts["cell_type"]["id_column"] is None


def test_read_step_is_whole_shards_or_chunks_never_over_target():
    from cell_explorer_api.services.value_facts import _blocks, _read_step

    assert _read_step(chunk=4, shard=None, target=10) == 8
    assert _read_step(chunk=4, shard=16, target=40) == 32
    assert _read_step(chunk=4, shard=16, target=10) == 8, "a shard over the target: whole chunks"
    assert _read_step(chunk=16, shard=None, target=10) == 10, "a chunk over the target: capped"
    assert list(_blocks(10, 4)) == [slice(0, 4), slice(4, 8), slice(8, 10)]
    assert list(_blocks(0, 4)) == []


class _FakeArray:
    """A 1-D codes array with zarr's `chunks`/`shards`, recording each slice read."""

    def __init__(self, data, chunk, shard=None):
        self.data = np.asarray(data)
        self.shape = self.data.shape
        self.chunks = (chunk,)
        self.shards = (shard,) if shard else None
        self.reads: list[int] = []

    async def getitem(self, selection):
        if isinstance(selection, slice) and selection.start is not None:
            self.reads.append(selection.stop - selection.start)
        return self.data[selection]


class _FakeStore:
    def __init__(self, arrays):
        self.arrays = arrays

    async def get_array(self, path):
        return self.arrays[path]


async def test_a_shard_over_the_read_target_is_read_in_capped_slices(monkeypatch):
    from cell_explorer_api.services import value_facts

    rng = np.random.default_rng(0)
    n = 1_000
    codes = rng.integers(-1, 3, n).astype(np.int8)
    id_codes = rng.integers(-1, 2, n).astype(np.int8)
    arrays = {
        "obs/c/categories": _FakeArray(np.array(["a", "b", "c"]), 3),
        "obs/c/codes": _FakeArray(codes, 10, shard=500),
        "obs/c_id/categories": _FakeArray(np.array(["X:1", "X:2"]), 2),
        "obs/c_id/codes": _FakeArray(id_codes, 10, shard=500),
    }
    monkeypatch.setattr(value_facts, "_READ_TARGET", 64)
    counts, pairs = await value_facts.count_and_pair(_FakeStore(arrays), "c", "c_id")

    reads = arrays["obs/c/codes"].reads
    assert len(reads) > 1 and max(reads) <= 64 and sum(reads) == n
    assert arrays["obs/c_id/codes"].reads == reads
    assert counts == {label: int((codes == i).sum()) for i, label in enumerate("abc")}
    want: dict[str, list[str]] = {}
    for c, i in sorted({(int(c), int(i)) for c, i in zip(codes, id_codes) if c >= 0 and i >= 0}):
        want.setdefault("abc"[c], []).append(["X:1", "X:2"][i])
    assert pairs == want


async def test_small_read_target_gives_the_same_counts_and_pairs(parts, monkeypatch):
    from cell_explorer_api.services import value_facts

    monkeypatch.setattr(value_facts, "_READ_TARGET", 50)  # the fixture's one chunk is 120 codes
    from zarr_access import ZarrStore

    _, _, _, ds = parts
    zarr_store = await ZarrStore.open(f"{ds.base_url}/value_facts_v3.zarr")
    counts, pairs = await value_facts.count_and_pair(
        zarr_store, "cell_type", "cell_type_ontology_term_id")
    assert counts == {"T": 40, "B": 40, "NK": 40}
    assert pairs == {"T": ["CL:1"], "B": ["CL:2"], "NK": ["CL:3", "CL:4"]}


@pytest.mark.parametrize("path", ["primary_bool_v3.zarr", "primary_cat_v3.zarr"])
async def test_is_primary_data_is_not_paired_on_its_own(parts, path):
    session, dataset, store, ds = parts
    session.add(DatasetFieldBinding(store_id=store.id, field_key="is_primary", source_column="primary"))
    await session.flush()
    store.path = path
    row = await harvest_and_store(session, dataset, store, ds)
    primary = row.value_facts["primary"]
    assert primary["counts"] == {"maybe": 2, "no": 3, "yes": 3}
    assert primary["id_column"] is None and primary["id_pairs"] is None
    entries = (await session.exec(select(DatasetValueMap).where(
        DatasetValueMap.field_key == "is_primary"))).all()
    assert all(e.suggestion_source != "file_ids" for e in entries)


async def test_harvest_counts_use_the_store_links(parts):
    session, dataset, live, ds = parts
    session.add(DatasetFieldBinding(store_id=live.id, field_key="cell_type", source_column="big"))
    live.path = "elsewhere.zarr"  # frees value_facts_v3.zarr for the draft
    await session.flush()
    draft = await add_store(session, dataset, datasource_id=ds.id, path="value_facts_v3.zarr")
    (own,) = (await session.exec(select(DatasetFieldBinding).where(
        DatasetFieldBinding.store_id == draft.id))).all()
    own.source_column = "cell_type"
    await session.flush()
    row = await harvest_and_store(session, dataset, draft, ds)
    assert row.value_facts["cell_type"]["counts"] == {"T": 40, "B": 40, "NK": 40}


async def test_draft_harvest_does_not_suggest(parts):
    from cell_explorer_api.services.dataset_stores import activate_store
    from cell_explorer_api.services.metadata_harvest import suggest_on_activation

    session, dataset, live, ds = parts
    draft = await add_store(session, dataset, datasource_id=ds.id, path="primary_bool_v3.zarr")
    session.add(DatasetFieldBinding(store_id=draft.id, field_key="is_primary", source_column="primary"))
    await session.flush()

    async def maps():
        return (await session.exec(select(DatasetValueMap))).all()

    before = len(await maps())
    row = await harvest_and_store(session, dataset, draft, ds)
    assert len(await maps()) == before
    await activate_store(session, dataset, draft)
    await suggest_on_activation(session, dataset, row)
    assert len(await maps()) > before


async def test_a_missing_ids_column_keeps_the_counts(parts):
    session, dataset, store, ds = parts
    session.add(DatasetFieldBinding(store_id=store.id, field_key="cell_type",
                                    source_column="cell_type", id_column="gone"))
    await session.flush()
    row = await harvest_and_store(session, dataset, store, ds)
    ct = row.value_facts["cell_type"]
    assert ct["counts"] == {"T": 40, "B": 40, "NK": 40}
    assert (ct["id_pairs"], ct["id_column"]) == (None, None)


async def test_harvest_pairs_with_the_admin_set_ids_column(parts):
    session, dataset, store, ds = parts
    session.add(DatasetFieldBinding(store_id=store.id, field_key="cell_type",
                                    source_column="cell_type", id_column="cell_type_ontology_term_id"))
    await session.flush()
    row = await harvest_and_store(session, dataset, store, ds)
    ct = row.value_facts["cell_type"]
    assert ct["counts"] == {"T": 40, "B": 40, "NK": 40}
    assert ct["id_column"] == "cell_type_ontology_term_id"
    assert ct["id_pairs"] == {"T": ["CL:1"], "B": ["CL:2"], "NK": ["CL:3", "CL:4"]}
