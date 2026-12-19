"""The dataset schema's fields, and which column or constant feeds each one per dataset.

Fields live in the `fields` table (fixed schema fields plus admin-made custom
ones); the filters are the fields shown on the homepage. A store binds a field
with a `dataset_field_bindings` row: a column name, a constant, or both null
(none, the field is blocked); the active store's rows are the dataset's. No row
is auto: the eligible column named exactly the field's canonical, if no other
field has it.

Datasets do not share a schema, so nothing is guessed from column names beyond
that one exact match. Suggested names are hints shown to admins; they never
feed a field on their own. A column feeds at most one field: explicit bindings
first (in fields order), then auto in fields order (filters by their order,
then the other fields by key), never taking a column any binding names. A
turned-off filter keeps its binding and still holds its column.

These rules are applied when a response is built, never when data is stored, so
changing a binding takes effect on the next request without re-harvesting.
"""

import uuid
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Literal

from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from cell_explorer_api.db.models import (
    Dataset, DatasetFieldBinding, DatasetStore, DatasetStoreMetadata, Field, Filter,
)
from cell_explorer_api.services.dataset_stores import ACTIVE_STORE_JOIN

# (key, label, canonical). The fixed schema fields, seeded by the fields migration
# (which freezes its own copy). Only `is_primary` has a canonical other than its key (and never auto-binds).
SCHEMA_FIELDS: tuple[tuple[str, str, str], ...] = (
    ("tissue", "Tissue", "tissue"),
    ("cell_type", "Cell type", "cell_type"),
    ("disease", "Disease", "disease"),
    ("assay", "Assay", "assay"),
    ("organism", "Organism", "organism"),
    ("cancer_type", "Cancer type", "cancer_type"),
    ("sex", "Sex", "sex"),
    ("development_stage", "Development stage", "development_stage"),
    ("is_primary", "Is primary data", "is_primary_data"),
    ("donor_id", "Donor ID", "donor_id"),
    ("sample_id", "Sample ID", "sample_id"),
)

# Free-text identifiers: never mapped to ontology terms.
IDENTIFIER_FIELDS: tuple[str, ...] = ("donor_id", "sample_id")

# Fields that bind only explicitly: their canonical is a CELLxGENE column name we
# never detect implicitly.
NO_AUTO_FIELDS: frozenset[str] = frozenset({"is_primary"})

# Above this many distinct values a column is not a usable filter, and shipping
# its values would dominate the catalogue response.
FACET_VALUE_CAP = 100

# A column with up to this many categories can be bound to a field (its values
# are kept for value mapping, not shipped in the catalogue).
MAP_VALUE_CAP = 1000


@dataclass(frozen=True)
class ColumnFacts:
    name: str
    dtype: str | None  # None: no per-column facts (pre-facts harvest)
    cardinality: int | None
    values: tuple[str, ...] | None = None  # recorded values, when harvested


def is_eligible(name: str, dtype: str | None, cardinality: int | None) -> bool:
    """Whether a column can feed a field. Shared by harvest and the resolver."""
    return (
        dtype == "categorical"
        and cardinality is not None
        and cardinality <= MAP_VALUE_CAP
    )


def column_facts(obs_facets: Mapping[str, Mapping] | None) -> list[ColumnFacts]:
    """ColumnFacts for each column of a harvested `DatasetStoreMetadata.obs_facets`."""
    return [
        ColumnFacts(
            name, f.get("dtype"), f.get("cardinality"),
            tuple(f["values"]) if f.get("values") is not None else None,
        )
        for name, f in (obs_facets or {}).items()
    ]


@dataclass(frozen=True)
class FieldDef:
    key: str
    label: str
    kind: str                   # "schema" or "custom"
    canonical: str              # the one column name auto matches
    suggested: tuple[str, ...]  # admin hints only; never matched automatically
    filter_order: int | None    # None: not a filter
    filter_enabled: bool        # False for non-filters and turned-off filters


async def load_fields(db: AsyncSession) -> tuple[FieldDef, ...]:
    """Every field: filters by (order, key), then the other fields by key."""
    rows = (await db.exec(select(Field, Filter).join(Filter, Filter.key == Field.key, isouter=True))).all()
    defs = [
        FieldDef(
            fld.key, fld.label, fld.kind, fld.canonical, tuple(fld.suggested),
            flt.order if flt is not None else None,
            flt is not None and flt.enabled,
        )
        for fld, flt in rows
    ]
    return tuple(sorted(defs, key=lambda d: (d.filter_order is None, d.filter_order or 0, d.key)))


Bindings = dict[str, tuple[str | None, str | None]]  # field key -> (source_column, constant)


async def load_bindings(db: AsyncSession, dataset_id: uuid.UUID) -> Bindings:
    """A dataset's binding rows (its active store's): field key -> (source_column, constant)."""
    return (await load_all_bindings(db, [dataset_id]))[dataset_id]


async def load_all_bindings(
    db: AsyncSession, dataset_ids: Iterable[uuid.UUID],
) -> dict[uuid.UUID, Bindings]:
    """Active-store binding rows for many datasets in one query; every id gets a dict, maybe empty."""
    ids = list(dataset_ids)
    out: dict[uuid.UUID, Bindings] = {i: {} for i in ids}
    if not ids:
        return out
    rows = await db.exec(
        select(Dataset.id, DatasetFieldBinding)
        .join(DatasetStore, ACTIVE_STORE_JOIN)
        .join(DatasetFieldBinding, DatasetFieldBinding.store_id == DatasetStore.id)
        .where(Dataset.id.in_(ids))
    )
    for dataset_id, b in rows:
        out[dataset_id][b.field_key] = (b.source_column, b.constant)
    return out


async def load_store_bindings(db: AsyncSession, store_id: uuid.UUID) -> Bindings:
    """One store's binding rows, active or not."""
    return (await load_bindings_for_stores(db, [store_id]))[store_id]


async def load_bindings_for_stores(
    db: AsyncSession, store_ids: Iterable[uuid.UUID],
) -> dict[uuid.UUID, Bindings]:
    """Binding rows for many stores in one query; every id gets a dict, maybe empty."""
    ids = list(store_ids)
    out: dict[uuid.UUID, Bindings] = {i: {} for i in ids}
    if not ids:
        return out
    rows = await db.exec(
        select(DatasetFieldBinding).where(DatasetFieldBinding.store_id.in_(ids))
    )
    for b in rows:
        out[b.store_id][b.field_key] = (b.source_column, b.constant)
    return out


async def load_store_id_columns(db: AsyncSession, store_id: uuid.UUID) -> dict[str, str]:
    """One store's administrator-set IDs columns: field key -> column."""
    return (await load_id_columns_for_stores(db, [store_id]))[store_id]


async def load_id_columns_for_stores(
    db: AsyncSession, store_ids: Iterable[uuid.UUID],
) -> dict[uuid.UUID, dict[str, str]]:
    """IDs columns for many stores in one query; every id gets a dict, maybe empty."""
    ids = list(store_ids)
    out: dict[uuid.UUID, dict[str, str]] = {i: {} for i in ids}
    if not ids:
        return out
    rows = await db.exec(select(DatasetFieldBinding).where(
        DatasetFieldBinding.store_id.in_(ids), DatasetFieldBinding.id_column.is_not(None)))
    for b in rows:
        out[b.store_id][b.field_key] = b.id_column
    return out


@dataclass(frozen=True)
class Resolved:
    field: str
    state: Literal["auto", "column", "constant", "none"]
    # The column used, or for a problem, the bound column that could not be used.
    column: str | None
    constant: str | None
    values: list[str] | None  # the column's recorded values, or [constant]
    problem: Literal["missing", "ineligible"] | None  # the bound column cannot be used
    # Consumers (column_tags, filter_values) only use results with problem None.


def resolve_bindings(
    columns: Sequence[ColumnFacts],
    bindings: Mapping[str, tuple[str | None, str | None]],
    fields: Sequence[FieldDef],
) -> dict[str, Resolved]:
    """Resolve every field in `fields` for one dataset; a column feeds at most one field.

    `bindings` maps field key -> (source_column, constant); an absent key is
    auto. A binding for a key not in `fields` resolves nothing but still holds
    its column. Auto on a column without facts (old harvest) needs only the
    name match; an explicit column without facts is `missing`. Results are in
    `fields` order.
    """
    by_name = {c.name: c for c in columns}
    held = {column for column, _ in bindings.values() if column is not None}
    used: set[str] = set()
    result: dict[str, Resolved] = {}

    def _values(facts: ColumnFacts) -> list[str] | None:
        return list(facts.values) if facts.values is not None else None

    for f in fields:
        if f.key not in bindings:
            continue
        column, constant = bindings[f.key]
        if column is not None:
            facts = by_name.get(column)
            # No facts (dtype None, an old harvest) is missing too: eligibility is unknown.
            if facts is None or facts.dtype is None:
                result[f.key] = Resolved(f.key, "column", column, None, None, "missing")
            elif not is_eligible(facts.name, facts.dtype, facts.cardinality):
                result[f.key] = Resolved(f.key, "column", column, None, None, "ineligible")
            elif column in used:
                # Two bindings on one column (never stored by the API): first keeps it.
                result[f.key] = Resolved(f.key, "column", None, None, None, None)
            else:
                used.add(column)
                result[f.key] = Resolved(f.key, "column", column, None, _values(facts), None)
        elif constant is not None:
            result[f.key] = Resolved(f.key, "constant", None, constant, [constant], None)
        else:
            result[f.key] = Resolved(f.key, "none", None, None, None, None)

    for f in fields:
        if f.key in bindings:
            continue
        if f.key in NO_AUTO_FIELDS:
            result[f.key] = Resolved(f.key, "auto", None, None, None, None)
            continue
        facts = by_name.get(f.canonical)
        if (
            facts is not None
            and facts.name not in used | held
            and (facts.dtype is None or is_eligible(facts.name, facts.dtype, facts.cardinality))
        ):
            used.add(facts.name)
            result[f.key] = Resolved(f.key, "auto", facts.name, None, _values(facts), None)
        else:
            result[f.key] = Resolved(f.key, "auto", None, None, None, None)

    return {f.key: result[f.key] for f in fields}


def metadata_columns(metadata: DatasetStoreMetadata | None) -> list[ColumnFacts]:
    """The columns the resolver sees: harvested facts, else bare names (never-facts harvest)."""
    if metadata is None:
        return []
    facts = column_facts(metadata.obs_facets)
    if facts:
        return facts
    return [ColumnFacts(name, None, None) for name in (metadata.obs_columns or [])]


def resolve_for_dataset(
    metadata: DatasetStoreMetadata | None,
    bindings: Mapping[str, tuple[str | None, str | None]],
    fields: Sequence[FieldDef],
) -> dict[str, Resolved]:
    """resolve_bindings against one store's harvested metadata."""
    return resolve_bindings(metadata_columns(metadata), bindings, fields)


def _enabled_filters(fields: Sequence[FieldDef]) -> list[FieldDef]:
    return [f for f in fields if f.filter_order is not None and f.filter_enabled]


def filter_values(
    resolved: Mapping[str, Resolved], fields: Sequence[FieldDef],
) -> dict[str, list[str]]:
    """Filter key -> values, for enabled filters with non-empty values only."""
    out = {}
    for f in _enabled_filters(fields):
        r = resolved.get(f.key)
        if r is not None and r.problem is None and r.values:
            out[f.key] = list(r.values)
    return out


def column_tags(resolved: Mapping[str, Resolved], fields: Sequence[FieldDef]) -> dict[str, str]:
    """Column name -> filter key, for enabled filters fed by a column."""
    out = {}
    for f in _enabled_filters(fields):
        r = resolved.get(f.key)
        if r is not None and r.problem is None and r.column is not None:
            out[r.column] = f.key
    return out
