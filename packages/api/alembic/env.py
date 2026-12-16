import asyncio
from logging.config import fileConfig

from alembic import context
from sqlalchemy.ext.asyncio import create_async_engine
from sqlmodel import SQLModel

from cell_explorer_api.config import Settings
from cell_explorer_api.db.models import Dataset, Datasource  # noqa: F401 — register tables
from cell_explorer_api.db import oauth_models  # noqa: F401 — register tables
from cell_explorer_api.db import user_models  # noqa: F401 — register tables

config = context.config
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = SQLModel.metadata

# Tables left in the database for the rolling deploy but no longer modelled;
# the contract migration drops them. Autogenerate/check must not try to.
RETIRED_TABLES = {"dataset_metadata"}
# Columns kept one release for rolling deploys (the old pod still reads them);
# a later contract migration drops them.
RETIRED_COLUMNS = {
    ("datasets", "facet_columns"),
    ("datasets", "default_view"),
    ("dataset_field_bindings", "dataset_id"),
    ("filters", "label"),
    ("filters", "canonical"),
    ("filters", "suggested"),
}


def _include_object(obj, name, type_, reflected, compare_to) -> bool:
    if type_ == "table":
        return name not in RETIRED_TABLES
    if type_ == "column":
        return (obj.table.name, name) not in RETIRED_COLUMNS
    if type_ == "foreign_key_constraint":  # a retired column keeps its foreign key
        return not all((obj.table.name, c) in RETIRED_COLUMNS for c in obj.column_keys)
    return True


def _get_url() -> str:
    """Get database URL from app settings, falling back to alembic.ini."""
    try:
        settings = Settings()
        return settings.effective_database_url
    except Exception:
        return config.get_main_option("sqlalchemy.url")


def run_migrations_offline() -> None:
    """Run migrations in 'offline' mode."""
    url = _get_url()
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        include_object=_include_object,
    )
    with context.begin_transaction():
        context.run_migrations()


def do_run_migrations(connection) -> None:
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        include_object=_include_object,
    )
    with context.begin_transaction():
        context.run_migrations()


async def run_migrations_online() -> None:
    """Run migrations in 'online' mode with async engine."""
    connectable = create_async_engine(_get_url())
    async with connectable.connect() as connection:
        await connection.run_sync(do_run_migrations)
    await connectable.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    asyncio.run(run_migrations_online())
