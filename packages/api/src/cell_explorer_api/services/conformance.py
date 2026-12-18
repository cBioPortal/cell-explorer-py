"""Conformance level of one dataset store: explorable, described, harmonised.

A level holds when its own and every lower level's requirements hold. `missing`
lists the items blocking each level (empty where nothing is missing).

`conformance_many` assesses many stores with a fixed number of queries and also
returns per-field value counts; its counts and flags follow `build_value_map`.
"""

import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel
from sqlmodel import col, select
from sqlmodel.ext.asyncio.session import AsyncSession

from cell_explorer_api.db.models import (
    Dataset,
    DatasetStore,
    DatasetStoreMetadata,
    DatasetValueMap,
    OntologyTerm,
    ReferenceRelease,
)
from cell_explorer_api.services.descriptors import effective_descriptors
from cell_explorer_api.services.fields import Bindings, FieldDef, resolve_for_dataset
from cell_explorer_api.services.store_checks import explorable_problems
from cell_explorer_api.services.value_map.view import (
    Flag,
    active_releases,
    entry_flag,
    mapped_fields,
)

CORE_FIELDS = ("cell_type", "tissue", "disease", "assay", "organism")
SCHEMA_VERSION = "1.0.0"

Level = Literal["not_explorable", "explorable", "described", "harmonised"]


class MissingItem(BaseModel):
    text: str
    tab: Literal["fields", "ontology", "overview", "stores"]
    field: str | None = None


class Conformance(BaseModel):
    schema_version: str
    level: Level
    missing: dict[Literal["explorable", "described", "harmonised"], list[MissingItem]]


ActiveStores = dict[uuid.UUID, tuple[DatasetStore, DatasetStoreMetadata | None]]


async def load_active_stores(db: AsyncSession, dataset_ids: Sequence[uuid.UUID]) -> ActiveStores:
    """Active store and its metadata (None when never harvested) per dataset, in one query."""
    if not dataset_ids:
        return {}
    rows = (await db.exec(
        select(DatasetStore, DatasetStoreMetadata)
        .outerjoin(DatasetStoreMetadata, DatasetStoreMetadata.store_id == DatasetStore.id)
        .where(col(DatasetStore.dataset_id).in_(list(dataset_ids)), col(DatasetStore.is_active).is_(True))
    )).all()
    return {store.dataset_id: (store, md) for store, md in rows}


@dataclass(frozen=True)
class FieldCounts:
    """One bound schema field's values, as `build_value_map` counts them."""

    total: int | None  # recorded values; None when not recorded yet
    mapped: int
    suggested: int
    unmapped: int
    flagged: int
    orphaned: int
    deprecated: int  # confirmed values whose term is deprecated


@dataclass(frozen=True)
class Assessment:
    conformance: Conformance
    fields: dict[str, FieldCounts]  # bound schema fields, in `fields` order


def _values(n: int) -> str:
    return f"{n} value" if n == 1 else f"{n} values"


def _gene_symbols_known(metadata: DatasetStoreMetadata, store: DatasetStore) -> bool:
    d = effective_descriptors(metadata.descriptors, store.descriptor_overrides or {})
    return (
        d["gene_symbol_column"] is not None
        or d["gene_id_type"] == "symbol"
        or "gene_symbol_column" in (store.descriptor_overrides or {})
    )


# A map entry reduced to what counting needs: (status, flag).
_Entry = tuple[str, Flag | None]


async def _entries(
    db: AsyncSession, dataset_ids: list[uuid.UUID],
) -> dict[tuple[uuid.UUID, str], dict[str, _Entry]]:
    """Every entry of the datasets with its flag, per (dataset, field) and source value; 3 queries."""
    M = DatasetValueMap
    # Plain rows through the connection: ~1,000 entries per dataset, no ORM row processing.
    rows = (await (await db.connection()).execute(
        select(M.dataset_id, M.field_key, M.source_value, M.status, M.release_id, M.target)
        .where(col(M.dataset_id).in_(dataset_ids))
    )).all()
    out: dict[tuple[uuid.UUID, str], dict[str, _Entry]] = {}
    if not rows:
        return out
    releases = {r.id: r for r in (await db.exec(
        select(ReferenceRelease).where(ReferenceRelease.kind == "ontology"))).all()}
    active = active_releases(releases)
    deprecated: set[tuple[int, str]] = set()
    if active:
        deprecated = set((await db.exec(
            select(OntologyTerm.release_id, OntologyTerm.term_id).where(
                col(OntologyTerm.release_id).in_([r.id for r in active.values()]),
                col(OntologyTerm.deprecated).is_(True),
                col(OntologyTerm.term_id).in_(select(M.target).where(col(M.dataset_id).in_(dataset_ids))),
            ))).all())
    flags: dict[tuple[int | None, str], Flag | None] = {}  # targets repeat across datasets
    for dataset_id, field_key, value, status, release_id, target in rows:
        key = (release_id, target)
        if key not in flags:
            release = releases.get(release_id) if release_id is not None else None
            current = active.get(release.name) if release is not None else None
            flags[key] = entry_flag(release, current,
                                    current is not None and (current.id, target) in deprecated)
        out.setdefault((dataset_id, field_key), {})[value] = (status, flags[key])
    return out


def _assess(
    store: DatasetStore, metadata: DatasetStoreMetadata | None, fields: Sequence[FieldDef],
    bindings: Mapping[str, tuple[str | None, str | None]],
    entries: Mapping[tuple[uuid.UUID, str], Mapping[str, _Entry]],
) -> Assessment:
    labels = {f.key: f.label for f in fields}
    label = lambda key: labels.get(key, key)  # noqa: E731
    resolved = resolve_for_dataset(metadata, bindings, fields)
    facts = (metadata.value_facts if metadata is not None else None) or {}

    counts: dict[str, FieldCounts] = {}
    for f in mapped_fields(resolved, fields):
        r = resolved[f.key]
        by_value = entries.get((store.dataset_id, f.key), {})
        if r.constant is not None:
            values, known = [r.constant], True
        else:
            fact = facts.get(r.column)
            # Values not recorded (older harvest): nothing to judge drift against.
            known = fact is not None
            values = list(fact["values"]) if known else []
        found = [by_value.get(v) for v in values]
        statuses = [e[0] if e else None for e in found]
        present = set(values)
        counts[f.key] = FieldCounts(
            total=len(values) if known else None,
            mapped=statuses.count("confirmed"), suggested=statuses.count("suggested"),
            unmapped=statuses.count(None),
            flagged=sum(1 for e in found if e and e[1]),
            orphaned=sum(1 for v in by_value if known and v not in present),
            deprecated=sum(1 for e in found if e and e[0] == "confirmed" and e[1] == "deprecated"),
        )

    explorable = [MissingItem(text=p, tab="stores") for p in explorable_problems(metadata)]

    described: list[MissingItem] = []
    bound: list[str] = []
    for key in CORE_FIELDS:
        r = resolved.get(key)
        if r is not None and r.problem is None and (r.column is not None or r.constant is not None):
            bound.append(key)
        else:
            described.append(MissingItem(text=f"{label(key)}: no column assigned", tab="fields", field=key))
    if metadata is not None and metadata.descriptors is None:
        described.append(MissingItem(text="Refresh metadata to record descriptors", tab="overview"))
    elif metadata is not None and not _gene_symbols_known(metadata, store):
        described.append(MissingItem(text="Gene symbols unknown", tab="overview"))

    harmonised: list[MissingItem] = []
    for key in bound:
        c = counts.get(key)
        if c is None or c.total is None:
            harmonised.append(MissingItem(
                text=f"{label(key)}: refresh metadata to record values", tab="ontology", field=key))
            continue
        unconfirmed = c.suggested + c.unmapped
        if unconfirmed:
            harmonised.append(MissingItem(
                text=f"{label(key)}: {_values(unconfirmed)} not confirmed", tab="ontology", field=key))
        if c.deprecated:
            text = (f"{label(key)}: {_values(c.deprecated)} "
                    f"{'uses' if c.deprecated == 1 else 'use'} deprecated terms")
            harmonised.append(MissingItem(text=text, tab="ontology", field=key))

    level: Level = "not_explorable"
    if not explorable:
        level = "explorable"
        if not described:
            level = "described"
            if not harmonised:
                level = "harmonised"
    return Assessment(
        conformance=Conformance(
            schema_version=SCHEMA_VERSION, level=level,
            missing={"explorable": explorable, "described": described, "harmonised": harmonised},
        ),
        fields=counts,
    )


async def conformance_many(
    db: AsyncSession, stores: Sequence[tuple[DatasetStore, DatasetStoreMetadata | None]],
    fields: Sequence[FieldDef], bindings: Mapping[uuid.UUID, Bindings],
) -> dict[uuid.UUID, Assessment]:
    """Level and field counts per dataset, one store each, in at most 3 queries."""
    if not stores:
        return {}
    entries = await _entries(db, list(dict.fromkeys(store.dataset_id for store, _ in stores)))
    return {store.dataset_id: _assess(store, md, fields, bindings.get(store.dataset_id, {}), entries)
            for store, md in stores}


async def conformance(
    db: AsyncSession, dataset: Dataset, store: DatasetStore,
    metadata: DatasetStoreMetadata | None, fields: Sequence[FieldDef],
    bindings: Mapping[str, tuple[str | None, str | None]],
) -> Conformance:
    """One store's level (the dataset's active store or another of its stores)."""
    assessed = await conformance_many(db, [(store, metadata)], fields, {store.dataset_id: dict(bindings)})
    return assessed[store.dataset_id].conformance
