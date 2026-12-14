"""The catalogue's priority filters, and which obs column feeds each one per dataset.

The filters live in the `filters` table (seeded with tissue, cell_type, disease
and assay; names come from the `fields` table) and are loaded once per request; a turned-off filter is not loaded
for tagging, so it tags nothing, but datasets keep their mapping for it.

Datasets do not share a schema, so nothing is guessed from column names. Auto
mode takes only the exact canonical column (e.g. `tissue`) when it is present
and eligible. Suggested names (`organ`, `celltype`, ...) are hints shown to
admins; they never tag a column on their own. A per-dataset `facet_columns`
mapping overrides auto: a column name sets the feeding column, None switches
the filter off for that dataset.

These rules are applied when a response is built, never when data is stored, so
changing a mapping takes effect on the next request without re-harvesting.
"""

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass

from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from cell_explorer_api.db.models import Field, Filter

# Above this many distinct values a column is not a usable filter, and shipping
# its values would dominate the catalogue response.
FACET_VALUE_CAP = 100


@dataclass(frozen=True)
class FacetDefinition:
    key: str                    # canonical identity, e.g. "tissue"
    label: str                  # display, e.g. "Tissue"
    order: int                  # sidebar ordering
    canonical: str              # the one column name auto mode matches
    suggested: tuple[str, ...]  # admin hints only; never matched automatically
    enabled: bool = True


async def load_filters(db: AsyncSession, *, enabled_only: bool) -> tuple[FacetDefinition, ...]:
    """Filter definitions from the database, ordered; read once per request."""
    stmt = (
        select(Filter, Field).join(Field, Field.key == Filter.key)
        .order_by(Filter.order, Filter.key)
    )
    if enabled_only:
        stmt = stmt.where(Filter.enabled == True)  # noqa: E712
    rows = (await db.exec(stmt)).all()
    return tuple(
        FacetDefinition(f.key, fld.label, f.order, fld.canonical, tuple(fld.suggested), f.enabled)
        for f, fld in rows
    )


@dataclass(frozen=True)
class ColumnFacts:
    name: str
    dtype: str | None  # None: no per-column facts (pre-facts harvest)
    cardinality: int | None


def is_eligible(name: str, dtype: str | None, cardinality: int | None) -> bool:
    """Whether a column can feed a filter. Shared by harvest and the resolver."""
    return (
        dtype == "categorical"
        and cardinality is not None
        and cardinality <= FACET_VALUE_CAP
        # Ontology ids duplicate a readable column and are never useful labels.
        and not name.endswith("_ontology_term_id")
    )


def resolve_dataset_facets(
    columns: Iterable[ColumnFacts],
    facet_columns: Mapping[str, str | None] | None,
    definitions: Sequence[FacetDefinition],
) -> dict[str, str]:
    """Map column name -> facet key for one dataset; at most one column per filter.

    Only the enabled filters are passed in; mapping keys of any other filter
    do not tag, but auto never takes a column any mapping key is set to (a
    turned-off filter still holds its column).
    """
    by_name = {c.name: c for c in columns}
    overrides = facet_columns or {}
    result: dict[str, str] = {}
    taken: set[str] = set()
    held = {column for column in overrides.values() if column is not None}

    for definition in definitions:
        if definition.key not in overrides:
            continue
        column = overrides[definition.key]
        facts = by_name.get(column) if column is not None else None
        if facts is not None and is_eligible(facts.name, facts.dtype, facts.cardinality):
            result[facts.name] = definition.key
            taken.add(facts.name)

    for definition in definitions:
        if definition.key in overrides or definition.canonical in taken | held:
            continue
        facts = by_name.get(definition.canonical)
        if facts is None:
            continue
        if facts.dtype is None or is_eligible(facts.name, facts.dtype, facts.cardinality):
            result[facts.name] = definition.key
            taken.add(facts.name)

    return result


def column_facts(obs_facets: Mapping[str, Mapping] | None) -> list[ColumnFacts]:
    """ColumnFacts for each column of a harvested `DatasetStoreMetadata.obs_facets`."""
    return [
        ColumnFacts(name, f.get("dtype"), f.get("cardinality"))
        for name, f in (obs_facets or {}).items()
    ]


class FacetMappingError(ValueError):
    """An admin-supplied facet_columns mapping that cannot be stored."""


def validate_facet_columns(
    value: Mapping[str, str | None],
    obs_facets: Mapping[str, Mapping] | None,
    definitions_all: Sequence[FacetDefinition],
    stored: Mapping[str, str | None],
) -> dict[str, str | None]:
    """Check a facet_columns mapping against the filters and harvested columns.

    `definitions_all` is every filter, on or off; `stored` is the dataset's
    current mapping. Keys of enabled filters are replaced by the request. Keys
    of turned-off filters cannot change: one the request leaves out keeps its
    stored value, and one it carries must equal it. Turned-off filters still
    own their set columns, so another filter cannot take one.

    For enabled filters: a null value is always allowed (it switches the filter
    off for this dataset), even before any harvest. A column name needs
    recorded column facts, must be an eligible column of the latest successful
    harvest, and may feed only one filter. Returns a new dict, safe to assign
    to the dataset.
    """
    by_key = {d.key: d for d in definitions_all}
    for key in value:
        if key not in by_key:
            raise FacetMappingError(f"unknown filter: {key}")
    turned_off = {key for key, d in by_key.items() if not d.enabled}
    for key in value:
        if key in turned_off and (key not in stored or stored[key] != value[key]):
            raise FacetMappingError(f"{by_key[key].label} is turned off")

    enabled = {k: c for k, c in value.items() if k not in turned_off}
    kept = {k: c for k, c in stored.items() if k in turned_off}

    if any(c is not None for c in enabled.values()) and not obs_facets:
        raise FacetMappingError("refresh this dataset's metadata first")
    eligible = {c.name for c in column_facts(obs_facets) if is_eligible(c.name, c.dtype, c.cardinality)}
    # Turned-off filters' stored columns are held as is: not re-checked, but taken.
    holders = {column: by_key[key] for key, column in kept.items() if column is not None}
    for key, column in enabled.items():
        if column is None:
            continue
        if column not in eligible:
            raise FacetMappingError(f"{column} is not a categorical column with recorded values")
        holder = holders.get(column)
        if holder is not None and not holder.enabled:
            raise FacetMappingError(
                f"a column can feed only one filter: {column} (used by {holder.label}, turned off)"
            )
        if holder is not None:
            raise FacetMappingError(f"a column can feed only one filter: {column}")
        holders[column] = by_key[key]
    return {**enabled, **kept}
