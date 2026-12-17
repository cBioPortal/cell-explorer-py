"""SQLModel table definitions for the dataset catalog."""

import enum
import uuid
from datetime import datetime, timezone

from sqlalchemy import CheckConstraint, Index, Text, UniqueConstraint, text
from sqlmodel import Field as SQLField, JSON, Relationship, SQLModel, Column


def utcnow() -> datetime:
    """Return current UTC time as a timezone-naive datetime.

    SQLite stores datetimes without timezone info; using naive UTC
    keeps in-memory values consistent with what the DB returns.
    """
    return datetime.now(timezone.utc).replace(tzinfo=None)


class DatasourceType(str, enum.Enum):
    """Supported datasource types."""

    S3_CLOUDFRONT = "s3_cloudfront"
    HTTP_TOKEN = "http_token"


# One line per type, shown to admins next to the stored value.
DATASOURCE_TYPE_DESCRIPTIONS: dict[DatasourceType, str] = {
    DatasourceType.S3_CLOUDFRONT: "S3 behind CloudFront. Private datasets get signed cookies.",
    DatasourceType.HTTP_TOKEN: "HTTP server behind a token proxy. Private datasets get a signed JWT.",
}


class Datasource(SQLModel, table=True):
    """A storage backend where zarr datasets are hosted."""

    __tablename__ = "datasources"

    id: uuid.UUID = SQLField(default_factory=uuid.uuid4, primary_key=True)
    name: str
    type: DatasourceType
    base_url: str
    # Optional URL used for *server-side* fetches (chat agent, etc.) when the
    # deployment topology means the API can't reach `base_url` directly (e.g.
    # docker-compose where the api container can't hit host-port-mapped
    # localhost:8002 but can reach zarr-server:8000 on the compose network).
    # Falls back to base_url when None.
    internal_base_url: str | None = None
    credential_ref: str | None = None
    created_at: datetime = SQLField(default_factory=utcnow)
    updated_at: datetime = SQLField(default_factory=utcnow)

    datasets: list["Dataset"] = Relationship(back_populates="datasource")

    @property
    def fetch_base_url(self) -> str:
        """URL the API itself should use to fetch from this datasource."""
        return self.internal_base_url or self.base_url


class Collection(SQLModel, table=True):
    """A study or grouping that datasets belong to."""

    __tablename__ = "collections"

    id: uuid.UUID = SQLField(default_factory=uuid.uuid4, primary_key=True)
    name: str
    slug: str = SQLField(unique=True, index=True)
    description: str | None = None
    publication_url: str | None = None
    publication_citation: str | None = None
    license_name: str | None = None
    license_url: str | None = None
    source_url: str | None = None
    attribution_note: str | None = None
    created_at: datetime = SQLField(default_factory=utcnow)
    updated_at: datetime = SQLField(default_factory=utcnow)

    datasets: list["Dataset"] = Relationship(back_populates="collection")


class DatasetStore(SQLModel, table=True):
    """One converted copy of a dataset; exactly one per dataset is active."""

    __tablename__ = "dataset_stores"
    __table_args__ = (
        UniqueConstraint("dataset_id", "datasource_id", "path", name="uq_dataset_stores_location"),
        UniqueConstraint("dataset_id", "version", name="uq_dataset_stores_dataset_version"),
        Index(
            "uq_dataset_stores_one_active",
            "dataset_id",
            unique=True,
            sqlite_where=text("is_active"),
            postgresql_where=text("is_active"),
        ),
    )

    id: uuid.UUID = SQLField(default_factory=uuid.uuid4, primary_key=True)
    dataset_id: uuid.UUID = SQLField(foreign_key="datasets.id", index=True, ondelete="CASCADE")
    datasource_id: uuid.UUID = SQLField(foreign_key="datasources.id")
    path: str
    label: str | None = None
    # v1, v2… within the dataset, in the order stores are added; never reused.
    version: int
    is_active: bool = SQLField(default=False)
    # When the store last became the live one; None = never live.
    last_live_at: datetime | None = None
    # Unused until a later phase.
    descriptor_overrides: dict = SQLField(
        default_factory=dict,
        sa_column=Column(JSON, nullable=False, server_default="{}"),
    )
    # What the viewer opens with; the active store's is the dataset's.
    default_view: dict | None = SQLField(default=None, sa_column=Column(JSON, nullable=True))
    created_at: datetime = SQLField(default_factory=utcnow)
    updated_at: datetime = SQLField(default_factory=utcnow)


class Dataset(SQLModel, table=True):
    """A single zarr dataset within a datasource."""

    __tablename__ = "datasets"

    id: uuid.UUID = SQLField(default_factory=uuid.uuid4, primary_key=True)
    datasource_id: uuid.UUID = SQLField(foreign_key="datasources.id")
    # Nullable: datasets predating collections stay valid, and deleting a
    # collection orphans its datasets rather than deleting them.
    collection_id: uuid.UUID | None = SQLField(
        default=None, foreign_key="collections.id", index=True, ondelete="SET NULL"
    )
    name: str
    slug: str = SQLField(unique=True, index=True)
    path: str
    description: str | None = None
    is_public: bool = SQLField(default=False)
    required_roles: list[str] = SQLField(default_factory=list, sa_column=Column(JSON))
    prompt_addendum: str | None = SQLField(default=None, sa_type=Text)
    chat_enabled: bool = SQLField(default=False)
    # Signed-out visitors may chat on this dataset (only with chat_enabled
    # and is_public too). Switched on per event, e.g. a conference.
    anonymous_chat: bool = SQLField(default=False)
    # MCP clients may read this dataset when it is private (roles still apply).
    mcp_enabled: bool = SQLField(default=False)
    # "primary" or "derived"; a derived dataset names its parents in dataset_lineage.
    primary_status: str = SQLField(
        default="primary", sa_column_kwargs={"server_default": "primary"}
    )
    # The highest store version handed out, so a deleted store's number is never reused.
    last_store_version: int = SQLField(default=0, sa_column_kwargs={"server_default": "0"})
    created_at: datetime = SQLField(default_factory=utcnow)
    updated_at: datetime = SQLField(default_factory=utcnow)

    datasource: Datasource | None = Relationship(back_populates="datasets")
    collection: Collection | None = Relationship(back_populates="datasets")


class DatasetLineage(SQLModel, table=True):
    """A derived dataset's parent: `dataset_id` was derived from `derived_from_dataset_id`."""

    __tablename__ = "dataset_lineage"

    dataset_id: uuid.UUID = SQLField(
        foreign_key="datasets.id", primary_key=True, ondelete="CASCADE"
    )
    derived_from_dataset_id: uuid.UUID = SQLField(
        foreign_key="datasets.id", primary_key=True, ondelete="CASCADE"
    )


class DatasetStoreMetadata(SQLModel, table=True):
    """Harvested zarr store facts for one dataset store.

    Value columns hold the last *successful* harvest; the bookkeeping columns
    describe the last *attempt*. A failed harvest therefore records the failure
    without blanking counts already shown in the catalog.
    """

    __tablename__ = "dataset_store_metadata"

    store_id: uuid.UUID = SQLField(
        foreign_key="dataset_stores.id", primary_key=True, ondelete="CASCADE"
    )

    # --- last successful harvest ---
    n_obs: int | None = SQLField(default=None)
    n_vars: int | None = SQLField(default=None)
    zarr_version: int | None = SQLField(default=None)
    obsm_keys: list[str] = SQLField(default_factory=list, sa_column=Column(JSON))
    # obsm key -> number of columns in that embedding.
    obsm_ncols: dict = SQLField(
        default_factory=dict,
        sa_column=Column(JSON, nullable=False, server_default="{}"),
    )
    obs_columns: list[str] = SQLField(default_factory=list, sa_column=Column(JSON))
    var_columns: list[str] = SQLField(default_factory=list, sa_column=Column(JSON))
    # Facet-relevant facts per obs column, keyed by the column's REAL name.
    # Deliberately uninterpreted: canonical facet identity is resolved when the
    # response is built, so a mapping correction never requires a re-harvest.
    obs_facets: dict = SQLField(default_factory=dict, sa_column=Column(JSON))
    layers: list[str] = SQLField(default_factory=list, sa_column=Column(JSON))
    x_dtype: str | None = SQLField(default=None)
    x_encoding: str | None = SQLField(default=None)
    # Strata summary. NULL = unknown (never harvested with this column, or the
    # strata read failed); {"schema_version": None, "atomic": None, "coarse": []}
    # = harvested, no strata.
    strata: dict | None = SQLField(default=None, sa_column=Column(JSON, nullable=True))
    # Per obs column, the distinct values and counts behind the value map,
    # uninterpreted like obs_facets.
    value_facts: dict = SQLField(
        default_factory=dict, sa_column=Column(JSON, nullable=False, server_default="{}")
    )
    # Detected descriptors (x_value_type, gene_symbol_column, gene_id_type,
    # gene_reference). NULL = harvested before descriptors existed.
    descriptors: dict | None = SQLField(default=None, sa_column=Column(JSON, nullable=True))
    fetched_at: datetime | None = SQLField(default=None)

    # --- last attempt ---
    last_attempt_at: datetime = SQLField(default_factory=utcnow)
    status: str = SQLField(default="error")  # "ok" | "error"
    error: str | None = SQLField(default=None)


class ChatThread(SQLModel, table=True):
    """A single chat conversation owned by one user, scoped to one dataset."""

    __tablename__ = "chat_threads"

    id: uuid.UUID = SQLField(default_factory=uuid.uuid4, primary_key=True)
    user_sub: str = SQLField(index=True)  # Keycloak `sub` claim
    dataset_id: uuid.UUID = SQLField(foreign_key="datasets.id", index=True, ondelete="CASCADE")
    title: str
    created_at: datetime = SQLField(default_factory=utcnow)
    updated_at: datetime = SQLField(default_factory=utcnow)


# Thread list query: one user's threads on one dataset, newest first.
Index(
    "idx_chat_threads_user_dataset_updated",
    ChatThread.__table__.c.user_sub,
    ChatThread.__table__.c.dataset_id,
    ChatThread.__table__.c.updated_at.desc(),
)


class ChatMessageRow(SQLModel, table=True):
    """One persisted chat message belonging to a thread."""

    __tablename__ = "chat_messages"
    __table_args__ = (
        Index("idx_chat_messages_thread_created", "thread_id", "created_at"),
    )

    id: uuid.UUID = SQLField(default_factory=uuid.uuid4, primary_key=True)
    thread_id: uuid.UUID = SQLField(foreign_key="chat_threads.id", index=True, ondelete="CASCADE")
    role: str  # "user" | "assistant"
    content: str
    created_at: datetime = SQLField(default_factory=utcnow)
    # Set on assistant rows when Langfuse tracing is enabled. Used by the
    # feedback PUT route to forward thumbs ratings to Langfuse Scores.
    langfuse_trace_id: str | None = SQLField(default=None, index=True)


class ChatUsage(SQLModel, table=True):
    """Signed-out chat questions counted per visitor, per IP hash, per day.

    One row per (kind, key, window): kind "visitor" (key = anonymous ID) and
    "ip" (key = SHA-256 of the IP) use clock-hour windows; "day" (key "*")
    uses UTC days. Kept in the DB so every replica sees the same counts.
    """

    __tablename__ = "chat_usage"
    __table_args__ = (
        UniqueConstraint("kind", "key", "window_start", name="uq_chat_usage_kind_key_window"),
    )

    id: uuid.UUID = SQLField(default_factory=uuid.uuid4, primary_key=True)
    kind: str
    key: str
    window_start: datetime
    count: int = 0


class ChatFeedback(SQLModel, table=True):
    """Per-user thumbs feedback on one assistant chat message."""

    __tablename__ = "chat_feedback"
    __table_args__ = (
        UniqueConstraint("message_id", "user_sub", name="uq_chat_feedback_message_user"),
    )

    id: uuid.UUID = SQLField(default_factory=uuid.uuid4, primary_key=True)
    message_id: uuid.UUID = SQLField(
        foreign_key="chat_messages.id", index=True, ondelete="CASCADE"
    )
    user_sub: str = SQLField(index=True)
    rating: str  # "up" | "down"; validated by Pydantic at the route layer
    comment: str | None = None
    created_at: datetime = SQLField(default_factory=utcnow)
    updated_at: datetime = SQLField(default_factory=utcnow)


# Register the OAuth tables on the same metadata, so create_all sees them.
from cell_explorer_api.db import oauth_models  # noqa: E402,F401
from cell_explorer_api.db import user_models  # noqa: E402,F401


class Filter(SQLModel, table=True):
    """A priority filter: a field shown on the homepage, with its order."""

    __tablename__ = "filters"

    key: str = SQLField(primary_key=True, foreign_key="fields.key")
    order: int
    enabled: bool = SQLField(default=True)
    created_at: datetime = SQLField(default_factory=utcnow)
    updated_at: datetime = SQLField(default_factory=utcnow)


# sqlmodel's `Field` is imported as `SQLField`, so this model can keep the name.
class Field(SQLModel, table=True):
    """A dataset-schema field: a fixed schema field or an admin-made custom one."""

    __tablename__ = "fields"

    key: str = SQLField(primary_key=True)  # immutable identity, e.g. "tissue"
    label: str
    kind: str  # "schema" or "custom"; immutable
    canonical: str  # the one column name auto mode matches
    suggested: list[str] = SQLField(
        default_factory=list,
        sa_column=Column(JSON, nullable=False, server_default="[]"),
    )
    description: str | None = None
    created_at: datetime = SQLField(default_factory=utcnow)
    updated_at: datetime = SQLField(default_factory=utcnow)


class DatasetFieldBinding(SQLModel, table=True):
    """What feeds one field on one store; no row = auto. The active store's rows are the dataset's.

    `source_column` set = that obs column, `constant` set = one value for every
    cell, both null = none (the field is blocked on this store).
    `id_column`, optional and set only by an administrator, names a column of
    ontology IDs for the field's values; it is only set with `source_column`.
    """

    __tablename__ = "dataset_field_bindings"
    __table_args__ = (
        UniqueConstraint("store_id", "field_key", name="uq_dataset_field_bindings_store_field"),
        CheckConstraint(
            "source_column IS NULL OR constant IS NULL",
            name="ck_dataset_field_bindings_one_source",
        ),
    )

    id: uuid.UUID = SQLField(default_factory=uuid.uuid4, primary_key=True)
    store_id: uuid.UUID = SQLField(foreign_key="dataset_stores.id", ondelete="CASCADE")
    field_key: str = SQLField(foreign_key="fields.key")
    source_column: str | None = None
    constant: str | None = None
    id_column: str | None = None


class DatasetValueMap(SQLModel, table=True):
    """One dataset's map from a raw value of a field's column to a target.

    `target` is an ontology term id or a sentinel; `status` says how it got there.
    Matching is exact: "Normal" and "normal " are separate entries.
    """

    __tablename__ = "dataset_value_map"
    __table_args__ = (
        UniqueConstraint("dataset_id", "field_key", "source_value", name="uq_value_map_entry"),
    )

    id: int | None = SQLField(default=None, primary_key=True)
    dataset_id: uuid.UUID = SQLField(foreign_key="datasets.id", ondelete="CASCADE")
    field_key: str
    source_value: str
    target: str
    status: str
    suggestion_source: str | None = None
    release_id: int | None = SQLField(default=None, foreign_key="reference_releases.id")
    updated_by: str
    updated_at: datetime = SQLField(default_factory=utcnow)


class DatasetValueMapHistory(SQLModel, table=True):
    """Append-only log of value map changes; one row per changed entry, grouped by batch."""

    __tablename__ = "dataset_value_map_history"
    __table_args__ = (Index("ix_value_map_history_dataset_at", "dataset_id", "at"),)

    id: int | None = SQLField(default=None, primary_key=True)
    batch_id: uuid.UUID = SQLField(index=True)
    dataset_id: uuid.UUID = SQLField(foreign_key="datasets.id", ondelete="CASCADE")
    field_key: str
    source_value: str
    old_target: str | None = None
    old_status: str | None = None
    new_target: str | None = None
    new_status: str | None = None
    release_id: int | None = SQLField(default=None, foreign_key="reference_releases.id")
    action: str
    actor: str
    at: datetime = SQLField(default_factory=utcnow)


class ReferenceRelease(SQLModel, table=True):
    """One loaded version of a vendored reference file (an ontology or a gene list)."""

    __tablename__ = "reference_releases"
    __table_args__ = (
        UniqueConstraint("kind", "name", "organism", "version", name="uq_reference_releases_version"),
        # At most one active release per file; coalesce so a NULL organism still counts.
        Index(
            "uq_reference_releases_one_active", "kind", "name", text("coalesce(organism, '')"),
            unique=True, sqlite_where=text("active"), postgresql_where=text("active"),
        ),
    )

    id: int | None = SQLField(default=None, primary_key=True)
    kind: str  # "ontology" or "genes"
    name: str
    organism: str | None = None
    version: str
    active: bool = True
    loaded_at: datetime = SQLField(default_factory=utcnow)


class OntologyTerm(SQLModel, table=True):
    """A term of one ontology release, loaded when a dataset first uses it."""

    __tablename__ = "ontology_terms"

    release_id: int = SQLField(foreign_key="reference_releases.id", primary_key=True)
    term_id: str = SQLField(primary_key=True)
    label: str
    deprecated: bool = False
    replaced_by: str | None = None


class TermAncestor(SQLModel, table=True):
    """One ancestor of a term within a release."""

    __tablename__ = "term_ancestors"
    __table_args__ = (Index("ix_term_ancestors_ancestor_term", "ancestor_id", "term_id"),)

    release_id: int = SQLField(foreign_key="reference_releases.id", primary_key=True)
    term_id: str = SQLField(primary_key=True)
    ancestor_id: str = SQLField(primary_key=True)
