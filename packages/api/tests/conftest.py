import socket
import sys
from pathlib import Path

import anndata as ad
import numpy as np
import pandas as pd
import pytest
import pytest_asyncio
import zarr
from aiohttp import web
from fastapi.testclient import TestClient

# importlib import mode adds no path; test helpers (log_events, factories) sit beside the tests.
sys.path.insert(0, str(Path(__file__).parent))


@pytest.fixture()
def static_dir(tmp_path: Path) -> Path:
    """Create a temporary directory with a minimal index.html."""
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "index.html").write_text("<!doctype html><html><body>app</body></html>")
    assets = dist / "assets"
    assets.mkdir()
    (assets / "main.js").write_text("console.log('hello')")
    return dist


@pytest.fixture()
def shell_dir(tmp_path: Path) -> Path:
    """A static dir whose index.html mirrors the real frontend shell."""
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "index.html").write_text(
        "<!doctype html>\n"
        '<html lang="en">\n'
        "  <head>\n"
        '    <meta charset="UTF-8" />\n'
        '    <link rel="icon" href="/favicon.ico" sizes="16x16 32x32 48x48" />\n'
        '    <link rel="icon" type="image/svg+xml" href="/favicon.svg" />\n'
        '    <link rel="apple-touch-icon" href="/apple-touch-icon.png" />\n'
        '    <link rel="manifest" href="/site.webmanifest" />\n'
        '    <meta name="theme-color" content="#123a5e" />\n'
        "    <title>cBioPortal Cell Explorer</title>\n"
        "    <script>\n"
        "      (function(l) {\n"
        "        if (l.search[1] === '/') {\n"
        "          window.history.replaceState(null, null, l.pathname);\n"
        "        }\n"
        "      }(window.location))\n"
        "    </script>\n"
        "  </head>\n"
        '  <body><div id="root"></div></body>\n'
        "</html>\n"
    )
    (dist / "site.webmanifest").write_text(
        '{\n  "name": "cBioPortal Cell Explorer",\n'
        '  "short_name": "Cell Explorer",\n'
        '  "background_color": "#0d2c48",\n'
        '  "theme_color": "#123a5e",\n'
        '  "icons": [\n'
        '    { "src": "./favicon-192x192.png", "sizes": "192x192", "type": "image/png" },\n'
        '    { "src": "./favicon-512x512.png", "sizes": "512x512", "type": "image/png" }\n'
        "  ]\n}\n"
    )
    assets = dist / "assets"
    assets.mkdir()
    (assets / "main.js").write_text("console.log('hello')")
    return dist


@pytest.fixture(autouse=True)
def _empty_user_cache():
    """Resolved users are cached per process; don't let one test's entries reach another."""
    from cell_explorer_api.services import users

    users._cache.clear()
    yield
    users._cache.clear()


@pytest.fixture()
def tables_db_engine(tmp_path: Path):
    """An engine on a fresh file database with every table created.

    NullPool: TestClient runs each request on its own event loop, and pooled
    aiosqlite connections outliving it warn when garbage-collected.
    """
    from sqlalchemy import create_engine
    from sqlalchemy.ext.asyncio import create_async_engine
    from sqlalchemy.pool import NullPool
    from sqlmodel import SQLModel

    import cell_explorer_api.db.models  # noqa: F401  (registers the tables)
    import cell_explorer_api.db.oauth_models  # noqa: F401
    import cell_explorer_api.db.user_models  # noqa: F401

    path = tmp_path / "tables.db"
    sync_engine = create_engine(f"sqlite:///{path}")
    SQLModel.metadata.create_all(sync_engine)
    sync_engine.dispose()
    return create_async_engine(f"sqlite+aiosqlite:///{path}", poolclass=NullPool)


@pytest.fixture()
def client() -> TestClient:
    """Test client with no static serving (API-only mode)."""
    from cell_explorer_api.main import create_app

    app = create_app()
    return TestClient(app)


# --- Fixtures serving generated zarr stores over HTTP -----------------------
#
# Mirrors packages/zarr-access/tests/conftest.py, but generates tiny stores at
# test time rather than shipping fixtures — the error cases (non-AnnData store,
# absent X) have no checked-in equivalent, and a 12x5 matrix keeps the suite fast.


def _find_free_port() -> int:
    with socket.socket() as s:
        s.bind(("", 0))
        return s.getsockname()[1]


def _tiny_adata() -> "ad.AnnData":
    n_obs, n_vars = 12, 5
    X = np.arange(n_obs * n_vars, dtype="float32").reshape(n_obs, n_vars)
    obs = pd.DataFrame(
        {
            # categorical, under the cap — values must be read
            "cell_type": pd.Categorical(["T"] * 6 + ["B"] * 6),
            "tissue": pd.Categorical(["lung"] * 4 + ["liver"] * 4 + ["brain"] * 4),
            # categorical ontology twin — excluded by name, never read
            "tissue_ontology_term_id": pd.Categorical(["UBERON:0002048"] * 12),
            # categorical, one distinct value per cell — the shape of a real id
            # column. At 12 cells this is still under the default cap; the cap
            # itself is exercised by monkeypatching FACET_VALUE_CAP.
            "observation_joinid": pd.Categorical([f"cell{i}" for i in range(n_obs)]),
            # numeric — recorded, never carries values
            "n_counts": np.arange(n_obs, dtype="float32"),
        },
        index=[f"cell{i}" for i in range(n_obs)],
    )
    var = pd.DataFrame(
        {"feature_name": [f"GENE{i}" for i in range(n_vars)]},
        index=[f"ENSG{i:05d}" for i in range(n_vars)],
    )
    adata = ad.AnnData(X=X, obs=obs, var=var)
    adata.obsm["X_umap"] = np.zeros((n_obs, 2), dtype="float32")
    adata.layers["counts"] = X.copy()
    return adata


def _counts_adata(sparse: bool = False) -> "ad.AnnData":
    """Integer counts, Ensembl var index, symbols in feature_name, cellxgene schema."""
    import scipy.sparse as sp

    n_obs, n_vars = 12, 5
    X = np.random.default_rng(0).integers(0, 9, size=(n_obs, n_vars)).astype("float32")
    X[0, 0] = 3  # never an all-zero sample
    adata = ad.AnnData(
        X=sp.csr_matrix(X) if sparse else X,
        obs=pd.DataFrame(index=[f"cell{i}" for i in range(n_obs)]),
        var=pd.DataFrame(
            {"feature_name": ["CD3E", "MS4A1", "HLA-DRA", "MT-CO1", "TP53"]},
            index=[f"ENSG{i + 1:011d}" for i in range(n_vars)],
        ),
    )
    adata.uns["schema_version"] = "5.2.0"
    return adata


def _categorical_symbols_adata() -> "ad.AnnData":
    """Dense scaled X, symbols in a categorical var column; only ACTB is non-zero."""
    n_obs, n_vars = 12, 40
    X = np.zeros((n_obs, n_vars), dtype="float32")
    names = [f"G{i}" for i in range(n_vars)]
    names[3] = "ACTB"  # not an evenly spaced column
    X[:, 3] = np.linspace(-2, 2, n_obs)
    return ad.AnnData(
        X=X,
        obs=pd.DataFrame(index=[f"cell{i}" for i in range(n_obs)]),
        var=pd.DataFrame(
            {"feature_name": pd.Categorical(names)},
            index=[f"ENSG{i + 1:011d}" for i in range(n_vars)],
        ),
    )


def _chat_obs_adata() -> "ad.AnnData":
    """Every obs column shape chat's column listing has to describe."""
    n_obs = 120
    return ad.AnnData(
        X=np.zeros((n_obs, 3), dtype="float32"),
        obs=pd.DataFrame(
            {
                "cell_type": pd.Categorical(["T", "B", "NK"] * 40),
                # over the 50-category cap: counted, names not listed
                "donor": pd.Categorical([f"d{i % 60}" for i in range(n_obs)]),
                "n_counts": np.arange(n_obs, dtype="float32"),
                "n_genes": np.arange(n_obs, dtype="int32"),
                "is_primary": np.array([True, False] * 60),
                "barcode": [f"bc{i}" for i in range(n_obs)],
            },
            index=[f"cell{i}" for i in range(n_obs)],
        ),
    )


def _value_facts_adata() -> "ad.AnnData":
    """What value facts read: labels with an id twin, a 300-category column, uns scalars."""
    n_obs = 120
    labels = ["T", "B", "NK"] * 40
    # T and B pair 1:1; NK pairs with two ids (CL:3 on even cells, CL:4 on odd).
    ids = {"T": "CL:1", "B": "CL:2"}
    id_col = [
        ids.get(label, "CL:3" if i % 2 == 0 else "CL:4") for i, label in enumerate(labels)
    ]
    adata = ad.AnnData(
        X=np.zeros((n_obs, 3), dtype="float32"),
        obs=pd.DataFrame(
            {
                "cell_type": pd.Categorical(labels),
                "cell_type_ontology_term_id": pd.Categorical(id_col),
                # 300 categories (most unused): over the 100 facet cap, under the 1,000 map cap
                "big": pd.Categorical(
                    [f"b{i % 300}" for i in range(n_obs)],
                    categories=[f"b{i}" for i in range(300)],
                ),
            },
            index=[f"cell{i}" for i in range(n_obs)],
        ),
    )
    adata.uns["schema_version"] = "5.2.0"
    adata.uns["organism_ontology_term_id"] = "NCBITaxon:9606"
    return adata


def _primary_adata(categorical_ids: bool) -> "ad.AnnData":
    """A `primary` label column beside CELLxGENE's `is_primary_data` (bool, or categorical)."""
    labels = ["yes", "no", "yes", "no", "yes", "no", "maybe", "maybe"]
    flags = [True, False] * 4  # "maybe" pairs with both
    ids = pd.Categorical([str(f) for f in flags]) if categorical_ids else np.array(flags)
    return ad.AnnData(
        X=np.zeros((len(labels), 2), dtype="float32"),
        obs=pd.DataFrame(
            {"primary": pd.Categorical(labels), "is_primary_data": ids},
            index=[f"cell{i}" for i in range(len(labels))],
        ),
    )


@pytest.fixture(scope="session")
def zarr_fixtures(tmp_path_factory) -> Path:
    """Generate v2 + v3 AnnData stores and two malformed stores."""
    root = tmp_path_factory.mktemp("zarr-fixtures")

    # v3 — what production writes.
    ad.settings.zarr_write_format = 3
    _tiny_adata().write_zarr(str(root / "tiny_v3.zarr"))

    # v2 — consolidate explicitly so .zmetadata exists, matching real v2 stores.
    ad.settings.zarr_write_format = 2
    _tiny_adata().write_zarr(str(root / "tiny_v2.zarr"))
    zarr.consolidate_metadata(str(root / "tiny_v2.zarr"))

    ad.settings.zarr_write_format = 3
    _tiny_adata().write_zarr(str(root / "strata_v3.zarr"))
    strata_root = zarr.open_group(str(root / "strata_v3.zarr"), mode="a")
    atomic = strata_root.create_group("uns/strata/atomic")
    atomic.attrs.update(
        {"schema_version": "1.0", "axes": ["cell_type", "tissue"], "n_strata": 4}
    )
    coarse = strata_root.create_group("uns/strata/coarse_cell_type")
    coarse.attrs.update(
        {"schema_version": "1.0", "axes": ["cell_type"], "n_strata": 2}
    )
    # The store is served with consolidated metadata; refresh it so the new
    # groups are visible, as cell2zarr does after writing strata.
    zarr.consolidate_metadata(str(root / "strata_v3.zarr"))

    _counts_adata().write_zarr(str(root / "counts_v3.zarr"))
    _counts_adata(sparse=True).write_zarr(str(root / "counts_csr_v3.zarr"))

    _categorical_symbols_adata().write_zarr(str(root / "categorical_symbols_v3.zarr"))

    _chat_obs_adata().write_zarr(str(root / "chat_obs_v3.zarr"))
    _value_facts_adata().write_zarr(str(root / "value_facts_v3.zarr"))
    _primary_adata(categorical_ids=False).write_zarr(str(root / "primary_bool_v3.zarr"))
    _primary_adata(categorical_ids=True).write_zarr(str(root / "primary_cat_v3.zarr"))
    ad.settings.zarr_write_format = 2
    _chat_obs_adata().write_zarr(str(root / "chat_obs_v2.zarr"))
    zarr.consolidate_metadata(str(root / "chat_obs_v2.zarr"))
    # v2 without .zmetadata: no consolidated metadata to describe columns from.
    _chat_obs_adata().write_zarr(str(root / "chat_obs_v2_unconsolidated.zarr"))
    (root / "chat_obs_v2_unconsolidated.zarr" / ".zmetadata").unlink()

    # Restore the default so later tests in the session are unaffected.
    ad.settings.zarr_write_format = 3

    # Not an AnnData store at all: a bare group with one array.
    plain = zarr.open_group(str(root / "not_anndata.zarr"), mode="w", zarr_format=3)
    plain.create_array("values", shape=(4,), dtype="float32")

    # Claims to be AnnData but has no X.
    headless = zarr.open_group(str(root / "no_x.zarr"), mode="w", zarr_format=3)
    headless.attrs["encoding-type"] = "anndata"
    headless.attrs["encoding-version"] = "0.1.0"

    return root


@pytest_asyncio.fixture(scope="session", loop_scope="session")
async def zarr_server(zarr_fixtures):
    """Serve the generated stores over HTTP on a random port.

    This fixture is pinned to a session-scoped event loop. Any test module
    that consumes it (directly or via a fixture that depends on it) MUST set
    `pytestmark = pytest.mark.asyncio(loop_scope="session")` at module level —
    the root pyproject.toml defaults async test loops to function scope, and
    without that marker the test run deadlocks waiting on this fixture, with
    no error raised.
    """
    app = web.Application()
    app.router.add_static("/", zarr_fixtures, show_index=True)

    port = _find_free_port()
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", port)
    await site.start()

    yield f"http://127.0.0.1:{port}"
    await runner.cleanup()


def _add_seed_filters(session) -> None:
    """Add the migrations' schema fields and filter rows to a session; the caller commits."""
    from cell_explorer_api.db.seed import add_default_filters

    add_default_filters(session)


@pytest.fixture()
def seed_filters():
    """For app fixtures: `seed_filters(session)` adds the four default filters."""
    return _add_seed_filters


@pytest.fixture()
def edit_filter():
    """Sync helper: `edit_filter(engine, key, **fields)` updates or adds a filter (and its field)."""
    import asyncio

    from sqlmodel.ext.asyncio.session import AsyncSession

    from cell_explorer_api.db.models import Field, Filter

    field_names = {"label", "canonical", "suggested"}

    def _edit(engine, key, **fields):
        """Update or add a filter and its field: label/canonical/suggested live on the field."""
        field_values = {k: v for k, v in fields.items() if k in field_names}
        filter_values = {k: v for k, v in fields.items() if k not in field_names}

        async def run():
            async with AsyncSession(engine) as session:
                field = await session.get(Field, key)
                if field is None:
                    field = Field(key=key, kind="custom", **field_values)
                for name, value in field_values.items():
                    setattr(field, name, value)
                session.add(field)
                await session.flush()
                row = await session.get(Filter, key)
                if row is None:
                    row = Filter(key=key, **filter_values)
                for name, value in filter_values.items():
                    setattr(row, name, value)
                session.add(row)
                await session.commit()

        asyncio.run(run())

    return _edit


@pytest_asyncio.fixture()
async def filter_db():
    """In-memory DB session with the four default filters, as the migration seeds."""
    from sqlalchemy.ext.asyncio import create_async_engine
    from sqlmodel import SQLModel
    from sqlmodel.ext.asyncio.session import AsyncSession

    engine = create_async_engine("sqlite+aiosqlite://")
    async with engine.begin() as conn:
        await conn.run_sync(SQLModel.metadata.create_all)
    async with AsyncSession(engine) as session:
        _add_seed_filters(session)
        await session.commit()
        yield session
    await engine.dispose()
