"""The bindings migration: every facet_columns entry becomes a field binding."""

import json
import os
import sqlite3
import subprocess
import sys
import uuid
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlmodel.ext.asyncio.session import AsyncSession

from cell_explorer_api.db import create_engine
from cell_explorer_api.services.fields import (
    ColumnFacts, column_facts, column_tags, filter_values, is_eligible, load_bindings,
    load_fields, resolve_bindings,
)

API_ROOT = Path(__file__).resolve().parents[1]
FIELDS_REVISION = "b8e2f4a6c1d3"
BINDINGS_REVISION = "d1f3a5c7e9b2"


def _alembic(url: str, target: str, command: str = "upgrade") -> None:
    subprocess.run(
        [sys.executable, "-m", "alembic", "-c", "alembic.ini", command, target],
        cwd=API_ROOT,
        env={**os.environ, "DATABASE_URL": url},
        check=True,
    )


def cat(*values, n=None):
    return {"dtype": "categorical", "cardinality": n or len(values), "values": list(values)}


# slug -> (facet_columns, obs_facets, obs_columns). obs_facets {} = harvested before facets.
DATASETS = {
    "empty": ({}, {"tissue": cat("lung"), "cell_type": cat("T", "B"),
                   "disease": {"dtype": "categorical", "cardinality": 5000, "values": None}}, None),
    "organ": ({"tissue": "organ"}, {"organ": cat("liver"), "tissue": cat("x"),
                                    "cell_type": cat("T")}, None),
    "none": ({"cell_type": None}, {"cell_type": cat("T"), "tissue": cat("lung")}, None),
    # msi_status is a custom filter, turned off.
    "msi": ({"msi_status": "msi"}, {"msi": cat("MSI-H", "MSS"), "tissue": cat("colon")}, None),
    # The turned-off filter still holds `cell_type`, so Cell type's auto must not take it.
    "held": ({"msi_status": "cell_type"}, {"cell_type": cat("T"), "tissue": cat("lung")}, None),
    # A key that is no longer a filter or field: gets a custom field.
    "stale": ({"grade": "grade_col"}, {"grade_col": cat("G1"), "assay": cat("10x")}, None),
    "old": ({}, {}, ["tissue", "author_cell_type"]),
    # Assay and Disease were edited (see EDITED): auto follows the edited canonicals;
    # Disease's canonical is the non-filter schema field Sex's, and the filter wins.
    "edited": ({}, {"assay_name": cat("10x 3'"), "assay": cat("x"), "sex": cat("F", "M")}, None),
}
# Filter edits made before this migration (on the fields rows, as Task 1 moved them).
EDITED = {
    "assay": ("Assay type", "assay_name", ["protocol"]),
    "disease": ("Diagnosis", "sex", ["condition", "dx"]),
}


def _facts(obs_facets, obs_columns):
    """As the catalog builds them: fall back to bare names for an old harvest."""
    if obs_facets:
        return column_facts(obs_facets)
    return [ColumnFacts(name, None, None) for name in obs_columns or []]


def _old_db(tmp_path):
    db = tmp_path / "c.db"
    url = f"sqlite+aiosqlite:///{db}"
    _alembic(url, FIELDS_REVISION)
    conn = sqlite3.connect(db)
    now = "datetime('now')"
    conn.execute(
        "INSERT INTO fields (key, label, kind, canonical, suggested, created_at, updated_at) "
        f"VALUES ('msi_status', 'MSI status', 'custom', 'msi_status', '[\"msi\"]', {now}, {now})"
    )
    conn.execute(
        'INSERT INTO filters (key, "order", enabled, created_at, updated_at) '
        f"VALUES ('msi_status', 50, 0, {now}, {now})"
    )
    for key, (label, canonical, suggested) in EDITED.items():
        conn.execute("UPDATE fields SET label = ?, canonical = ?, suggested = ? WHERE key = ?",
                     (label, canonical, json.dumps(suggested), key))
    source = uuid.uuid4().hex
    conn.execute(
        "INSERT INTO datasources (id, name, type, base_url, created_at, updated_at) "
        f"VALUES (?, 'CDN', 's3_cloudfront', 'https://x.test', {now}, {now})",
        (source,),
    )
    ids = {}
    for slug, (facet_columns, obs_facets, obs_columns) in DATASETS.items():
        ids[slug] = dataset_id = uuid.uuid4().hex
        store_id = uuid.uuid4().hex
        conn.execute(
            "INSERT INTO datasets (id, datasource_id, name, slug, path, is_public, "
            "required_roles, chat_enabled, anonymous_chat, mcp_enabled, facet_columns, "
            f"created_at, updated_at) VALUES (?, ?, ?, ?, ?, 1, '[]', 0, 0, 0, ?, {now}, {now})",
            (dataset_id, source, slug, slug, slug, json.dumps(facet_columns)),
        )
        conn.execute(
            "INSERT INTO dataset_stores (id, dataset_id, datasource_id, path, is_active, "
            f"descriptor_overrides, created_at, updated_at) VALUES (?, ?, ?, ?, 1, '{{}}', {now}, {now})",
            (store_id, dataset_id, source, slug),
        )
        conn.execute(
            "INSERT INTO dataset_store_metadata (store_id, obs_facets, obs_columns, "
            f"last_attempt_at, status) VALUES (?, ?, ?, {now}, 'ok')",
            (store_id, json.dumps(obs_facets), json.dumps(obs_columns or list(obs_facets))),
        )
    conn.commit()
    conn.close()
    return db, url, ids


def resolve_dataset_facets(columns, facet_columns, definitions):
    """Frozen copy of the pre-bindings resolver (services/facets.py, removed after this
    migration): column -> filter key for (key, canonical) definitions of enabled filters."""
    by_name = {c.name: c for c in columns}
    overrides = facet_columns or {}
    result, taken = {}, set()
    held = {column for column in overrides.values() if column is not None}
    for key, _ in definitions:
        if key not in overrides:
            continue
        facts = by_name.get(overrides[key]) if overrides[key] is not None else None
        if facts is not None and is_eligible(facts.name, facts.dtype, facts.cardinality):
            result[facts.name] = key
            taken.add(facts.name)
    for key, canonical in definitions:
        if key in overrides or canonical in taken | held:
            continue
        facts = by_name.get(canonical)
        if facts is None:
            continue
        if facts.dtype is None or is_eligible(facts.name, facts.dtype, facts.cardinality):
            result[facts.name] = key
            taken.add(facts.name)
    return result


async def _old_tags(url):
    """Column -> filter key per dataset, from the old resolver on the pre-upgrade data."""
    engine = create_engine(url)
    async with AsyncSession(engine) as session:
        definitions = (await session.exec(text(
            'SELECT filters.key, fields.canonical FROM filters JOIN fields ON fields.key = filters.key '
            'WHERE filters.enabled ORDER BY filters."order", filters.key'
        ))).all()
    await engine.dispose()
    return {
        slug: resolve_dataset_facets(_facts(obs_facets, obs_columns), facet_columns, definitions)
        for slug, (facet_columns, obs_facets, obs_columns) in DATASETS.items()
    }


async def test_migration_preserves_filter_bar(tmp_path):
    db, url, ids = _old_db(tmp_path)
    old = await _old_tags(url)
    assert old["organ"] == {"organ": "tissue", "cell_type": "cell_type"}
    assert old["held"] == {"tissue": "tissue"}
    assert old["old"] == {"tissue": "tissue"}
    assert old["edited"] == {"assay_name": "assay", "sex": "disease"}

    _alembic(url, BINDINGS_REVISION)

    conn = sqlite3.connect(db)
    slugs = {v: k for k, v in ids.items()}
    rows = {
        (slugs[r[0]], r[1], r[2], r[3]) for r in conn.execute(
            "SELECT dataset_id, field_key, source_column, constant FROM dataset_field_bindings"
        )
    }
    grade = conn.execute(
        "SELECT label, kind, canonical, suggested FROM fields WHERE key = 'grade'"
    ).fetchone()
    edited = {
        r[0]: (r[1], r[2], json.loads(r[3])) for r in conn.execute(
            "SELECT key, label, canonical, suggested FROM fields WHERE key IN ('assay', 'disease')"
        )
    }
    fks = {
        (r[2], r[3], r[4], r[6])
        for r in conn.execute("PRAGMA foreign_key_list(dataset_field_bindings)")
    }
    conn.close()

    assert rows == {
        ("organ", "tissue", "organ", None),
        ("none", "cell_type", None, None),
        ("msi", "msi_status", "msi", None),
        ("held", "msi_status", "cell_type", None),
        ("stale", "grade", "grade_col", None),
    }
    assert grade == ("Grade", "custom", "grade", "[]")
    assert edited == {key: tuple(v) for key, v in EDITED.items()}
    assert fks == {("datasets", "dataset_id", "id", "CASCADE"),
                   ("fields", "field_key", "key", "NO ACTION")}

    # The app's loaders read the current schema (bindings on the active store).
    _alembic(url, "head")
    engine = create_engine(url)
    async with AsyncSession(engine) as session:
        fields = await load_fields(session)
        for slug, (_, obs_facets, obs_columns) in DATASETS.items():
            bindings = await load_bindings(session, uuid.UUID(ids[slug]))
            resolved = resolve_bindings(_facts(obs_facets, obs_columns), bindings, fields)
            assert column_tags(resolved, fields) == old[slug], slug
            # The homepage's values per filter: the tagged columns' recorded values.
            expected = {
                key: obs_facets[column]["values"]
                for column, key in old[slug].items()
                if (obs_facets.get(column) or {}).get("values")
            }
            assert filter_values(resolved, fields) == expected, slug
            if slug == "edited":
                # The schema field Sex shares the edited canonical; the filter keeps it.
                assert resolved["sex"].column is None
            if slug == "msi":
                # The turned-off custom filter's binding is stored and resolved, not shown.
                assert resolved["msi_status"].column == "msi"
                assert resolved["msi_status"].values == ["MSI-H", "MSS"]
    await engine.dispose()


def test_bindings_cascade_with_their_dataset(tmp_path):
    db, url, ids = _old_db(tmp_path)
    _alembic(url, BINDINGS_REVISION)

    conn = sqlite3.connect(db)
    conn.execute("PRAGMA foreign_keys=ON")  # as the app's engine does
    conn.execute("DELETE FROM datasets WHERE id = ?", (ids["organ"],))
    conn.commit()
    left = {r[0] for r in conn.execute("SELECT dataset_id FROM dataset_field_bindings")}
    conn.close()
    assert ids["organ"] not in left
    assert ids["msi"] in left


def test_binding_constraints(tmp_path):
    db, url, ids = _old_db(tmp_path)
    _alembic(url, BINDINGS_REVISION)

    conn = sqlite3.connect(db)
    insert = ("INSERT INTO dataset_field_bindings (id, dataset_id, field_key, source_column, "
              "constant) VALUES (?, ?, ?, ?, ?)")
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(insert, (uuid.uuid4().hex, ids["empty"], "organism", "org", "Homo sapiens"))
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(insert, (uuid.uuid4().hex, ids["organ"], "tissue", None, "Liver"))
    conn.execute(insert, (uuid.uuid4().hex, ids["empty"], "organism", None, "Homo sapiens"))
    conn.close()


def test_facet_columns_kept_one_release(tmp_path):
    """The old pod still reads facet_columns during a rolling deploy; it stays, unchanged."""
    db, url, ids = _old_db(tmp_path)
    _alembic(url, "head")

    conn = sqlite3.connect(db)
    column = {r[1]: (r[3], r[4]) for r in conn.execute("PRAGMA table_info(datasets)")}
    facet_columns = {r[0]: json.loads(r[1]) for r in conn.execute("SELECT slug, facet_columns FROM datasets")}
    conn.close()

    assert column["facet_columns"] == (1, "'{}'")  # NOT NULL with a server default
    assert facet_columns == {slug: fc for slug, (fc, _, _) in DATASETS.items()}


def test_downgrade_rebuilds_facet_columns_from_bindings(tmp_path):
    db, url, ids = _old_db(tmp_path)
    _alembic(url, BINDINGS_REVISION)
    # Binding edits the new app makes after the upgrade.
    conn = sqlite3.connect(db)
    insert = ("INSERT INTO dataset_field_bindings (id, dataset_id, field_key, source_column, "
              "constant) VALUES (?, ?, ?, ?, ?)")
    conn.execute("DELETE FROM dataset_field_bindings WHERE dataset_id = ?", (ids["organ"],))
    conn.execute(insert, (uuid.uuid4().hex, ids["empty"], "cell_type", "author_cell_type", None))
    conn.execute(insert, (uuid.uuid4().hex, ids["none"], "organism", None, "Homo sapiens"))
    conn.execute(insert, (uuid.uuid4().hex, ids["edited"], "disease", None, "healthy"))
    conn.commit()
    conn.close()

    _alembic(url, FIELDS_REVISION, command="downgrade")

    conn = sqlite3.connect(db)
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    facet_columns = {r[0]: json.loads(r[1]) for r in conn.execute("SELECT slug, facet_columns FROM datasets")}
    conn.close()

    assert "dataset_field_bindings" not in tables
    # column -> its name, none -> null, auto -> absent; constants have no facet_columns
    # form; only filter keys (the old app rejects others), so the stale `grade` goes.
    assert facet_columns == {
        "empty": {"cell_type": "author_cell_type"},
        "organ": {},
        "none": {"cell_type": None},
        "msi": {"msi_status": "msi"},
        "held": {"msi_status": "cell_type"},
        "stale": {},
        "old": {},
        "edited": {},
    }
