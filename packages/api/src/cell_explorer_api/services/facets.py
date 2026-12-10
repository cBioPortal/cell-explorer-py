"""The four catalogue filters, and which obs column feeds each one per dataset.

Datasets do not share a schema, so nothing is guessed from column names. Auto
mode takes only the exact canonical column (`tissue`, `cell_type`, `disease`,
`assay`) when it is present and eligible. Suggested names (`organ`, `celltype`,
...) are hints shown to admins; they never tag a column on their own. A
per-dataset `facet_columns` mapping overrides auto: a column name sets the
feeding column, None switches the filter off for that dataset.

These rules are applied when a response is built, never when data is stored, so
changing a mapping takes effect on the next request without re-harvesting.
"""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass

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

    @property
    def columns(self) -> tuple[str, ...]:
        return (self.canonical, *self.suggested)


FACET_DEFINITIONS: tuple[FacetDefinition, ...] = (
    FacetDefinition("tissue", "Tissue", 10, "tissue", ("organ", "tissue_site")),
    FacetDefinition("cell_type", "Cell type", 20, "cell_type", ("celltype", "author_cell_type")),
    FacetDefinition("disease", "Disease", 30, "disease", ("condition",)),
    FacetDefinition("assay", "Assay", 40, "assay", ()),
)

FACET_KEYS: frozenset[str] = frozenset(d.key for d in FACET_DEFINITIONS)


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
) -> dict[str, str]:
    """Map column name -> facet key for one dataset; at most one column per filter."""
    by_name = {c.name: c for c in columns}
    overrides = facet_columns or {}
    result: dict[str, str] = {}
    taken: set[str] = set()

    for definition in FACET_DEFINITIONS:
        if definition.key not in overrides:
            continue
        column = overrides[definition.key]
        facts = by_name.get(column) if column is not None else None
        if facts is not None and is_eligible(facts.name, facts.dtype, facts.cardinality):
            result[facts.name] = definition.key
            taken.add(facts.name)

    for definition in FACET_DEFINITIONS:
        if definition.key in overrides or definition.canonical in taken:
            continue
        facts = by_name.get(definition.canonical)
        if facts is None:
            continue
        if facts.dtype is None or is_eligible(facts.name, facts.dtype, facts.cardinality):
            result[facts.name] = definition.key
            taken.add(facts.name)

    return result


def resolve_facet_with(
    definitions: tuple[FacetDefinition, ...], column_name: str
) -> str | None:
    """Facet key whose canonical name equals the column. Removed in Task 3."""
    for definition in definitions:
        if column_name == definition.canonical:
            return definition.key
    return None


def resolve_facet(column_name: str) -> str | None:
    """Resolve against the module's definitions. Removed in Task 3."""
    return resolve_facet_with(FACET_DEFINITIONS, column_name)
