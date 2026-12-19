"""Read side of a dataset's value map: per-field values with entries, drift, flags; history.

Database rows only: labels and flags come from `OntologyTerm` rows (written on
save), never from parsing ontology files.
"""

import uuid
from collections.abc import Collection, Mapping, Sequence
from datetime import datetime
from typing import Literal

from pydantic import BaseModel
from sqlalchemy import case, distinct, func
from sqlmodel import col, select, tuple_
from sqlmodel.ext.asyncio.session import AsyncSession

from cell_explorer_api.db.models import (
    DatasetStore,
    DatasetStoreMetadata,
    DatasetValueMap,
    DatasetValueMapHistory,
    OntologyTerm,
    ReferenceRelease,
)
from cell_explorer_api.reference.fields import ORGANISM_LABELS, field_reference
from cell_explorer_api.services.fields import (
    IDENTIFIER_FIELDS, FieldDef, Resolved, load_store_bindings, resolve_for_dataset,
)

HISTORY_ROWS_PER_BATCH = 20


class Entry(BaseModel):
    target: str
    label: str | None
    status: str
    source: str | None
    release: str | None
    flag: Literal["deprecated", "older_release"] | None
    replaced_by: str | None
    updated_by: str
    updated_at: datetime


class ValueRow(BaseModel):
    value: str
    cells: int | None
    entry: Entry | None


class MapCounts(BaseModel):
    """Over `values` only: mapped + suggested + unmapped = len(values); flagged is a subset."""

    mapped: int
    suggested: int
    unmapped: int
    flagged: int


class FieldMap(BaseModel):
    field: str
    column: str | None
    constant: str | None
    ontologies: list[str]
    release: str | None
    placeholders: list[str]
    values: list[ValueRow]
    orphaned: list[ValueRow]
    counts: MapCounts


class ValueMapResponse(BaseModel):
    fields: list[FieldMap]
    recorded: bool


class HistoryRow(BaseModel):
    batch_id: uuid.UUID
    field: str
    value: str
    old_target: str | None
    old_status: str | None
    new_target: str | None
    new_status: str | None
    action: str
    actor: str
    at: datetime


class HistoryBatch(BaseModel):
    batch_id: uuid.UUID
    action: str  # the rows' action, or "mixed" (e.g. a PUT that sets and clears)
    actor: str
    at: datetime  # the batch's last row
    field_keys: list[str]
    count: int
    rows: list[HistoryRow]  # the first HISTORY_ROWS_PER_BATCH


def mapped_fields(resolved: Mapping[str, Resolved], fields: Sequence[FieldDef]) -> list[FieldDef]:
    """Schema fields that resolve to a usable column or a constant, in `fields` order."""
    out = []
    for f in fields:
        r = resolved.get(f.key)
        if f.kind == "schema" and f.key not in IDENTIFIER_FIELDS and r is not None and r.problem is None and (
                r.column is not None or r.constant is not None):
            out.append(f)
    return out


ConstantKey = tuple[uuid.UUID, str, str]  # (dataset id, field key, constant)


def constant_keys(dataset_id: uuid.UUID, bindings: Mapping[str, tuple[str | None, str | None]]) -> set[ConstantKey]:
    """The (dataset, field, constant) of each constant in a version's binding rows."""
    return {(dataset_id, key, constant) for key, (_, constant) in bindings.items() if constant is not None}


async def load_constant_terms(db: AsyncSession, keys: Collection[ConstantKey]) -> dict[ConstantKey, str]:
    """The confirmed term of each constant that has one, in one query."""
    if not keys:
        return {}
    rows = (await db.exec(select(
        DatasetValueMap.dataset_id, DatasetValueMap.field_key,
        DatasetValueMap.source_value, DatasetValueMap.target,
    ).where(
        col(DatasetValueMap.dataset_id).in_({k[0] for k in keys}),
        col(DatasetValueMap.source_value).in_({k[2] for k in keys}),
        DatasetValueMap.status == "confirmed",
    ))).all()
    return {(d, f, v): t for d, f, v, t in rows if (d, f, v) in keys}


async def still_recorded(
    db: AsyncSession, dataset_id: uuid.UUID, fields: Sequence[FieldDef], key: str, value: str,
) -> bool:
    """Whether any version of the dataset records `value` for field `key` (as its constant or a column value)."""
    stores = (await db.exec(select(DatasetStore).where(DatasetStore.dataset_id == dataset_id))).all()
    for store in stores:
        metadata = (await db.exec(
            select(DatasetStoreMetadata).where(DatasetStoreMetadata.store_id == store.id))).first()
        r = resolve_for_dataset(metadata, await load_store_bindings(db, store.id), fields).get(key)
        if r is None:
            continue
        recorded = recorded_values(r, (metadata.value_facts if metadata else None) or {}, None)
        if recorded is not None and value in recorded[0]:
            return True
    return False


def recorded_values(
    r: Resolved, facts: Mapping[str, Mapping], id_column: str | None,
) -> tuple[list[str], Mapping[str, Sequence[str]] | None] | None:
    """The values a resolved field maps and their id pairs; None when not recorded yet.

    Pairs count only when they were read from `id_column`, the IDs column an
    administrator set for the field: pairs recorded before it was set, or from
    another column, are ignored.
    """
    if r.constant is not None:
        return [r.constant], None
    if r.column in facts:
        entry = facts[r.column]
        same = id_column is not None and entry.get("id_column") == id_column
        return entry["values"], entry.get("id_pairs") if same else None
    return None


def _release_name(release: ReferenceRelease) -> str:
    return f"{release.name} {release.version}"


Flag = Literal["deprecated", "older_release"]


def active_releases(releases: Mapping[int, ReferenceRelease]) -> dict[str, ReferenceRelease]:
    """The active release per ontology name."""
    return {r.name: r for r in releases.values() if r.active}


def entry_flag(
    release: ReferenceRelease | None, current: ReferenceRelease | None, deprecated: bool,
) -> Flag | None:
    """An entry's flag from its own release and its ontology's active one (`current`).

    `deprecated`: the target is deprecated in `current`. Deprecated wins; otherwise an
    entry not saved under the active release is `older_release`. No release, no flag.
    """
    if release is None:
        return None
    if deprecated:
        return "deprecated"
    if current is None or current.id != release.id:
        return "older_release"
    return None


def store_values(
    metadata: DatasetStoreMetadata | None, resolved: Mapping[str, Resolved], fields: Sequence[FieldDef],
) -> dict[str, set[str]]:
    """Per listed field, the values one store records (fields not recorded yet are left out)."""
    facts = (metadata.value_facts if metadata is not None else None) or {}
    out: dict[str, set[str]] = {}
    for f in mapped_fields(resolved, fields):
        recorded = recorded_values(resolved[f.key], facts, None)
        if recorded is not None:
            out[f.key] = set(recorded[0])
    return out


async def build_value_map(
    db: AsyncSession, dataset_id: uuid.UUID, metadata: DatasetStoreMetadata | None,
    resolved: Mapping[str, Resolved], fields: Sequence[FieldDef],
    kept: Mapping[str, set[str]] | None = None,
) -> ValueMapResponse:
    """`kept`: per field, values another store (the active one) still records; their
    entries are shared, so they are not orphaned even when this store lacks them."""
    kept = kept or {}
    facts = (metadata.value_facts if metadata is not None else None) or {}
    listed = mapped_fields(resolved, fields)
    keys = [f.key for f in listed]
    entries = (await db.exec(select(DatasetValueMap).where(
        DatasetValueMap.dataset_id == dataset_id, col(DatasetValueMap.field_key).in_(keys),
    ))).all() if keys else []

    releases = {r.id: r for r in (await db.exec(
        select(ReferenceRelease).where(ReferenceRelease.kind == "ontology"))).all()}
    active = active_releases(releases)
    # Label rows from each entry's release, flag rows from its ontology's active release.
    wanted: set[tuple[int, str]] = set()
    for e in entries:
        if e.release_id in releases:
            wanted.add((e.release_id, e.target))
            current = active.get(releases[e.release_id].name)
            if current is not None:
                wanted.add((current.id, e.target))
    terms: dict[tuple[int, str], OntologyTerm] = {}
    if wanted:
        rows = (await db.exec(select(OntologyTerm).where(
            tuple_(OntologyTerm.release_id, OntologyTerm.term_id).in_(list(wanted))))).all()
        terms = {(t.release_id, t.term_id): t for t in rows}

    def entry(e: DatasetValueMap) -> Entry:
        release = releases.get(e.release_id) if e.release_id is not None else None
        label = flag = replaced_by = None
        if release is not None:
            own = terms.get((release.id, e.target))
            label = own.label if own else None
            current = active.get(release.name)
            now = terms.get((current.id, e.target)) if current else None
            flag = entry_flag(release, current, now is not None and now.deprecated)
            if flag == "deprecated":
                replaced_by = now.replaced_by
        elif e.field_key == "organism":
            label = ORGANISM_LABELS.get(e.target)
        return Entry(
            target=e.target, label=label, status=e.status, source=e.suggestion_source,
            release=_release_name(release) if release else None, flag=flag,
            replaced_by=replaced_by, updated_by=e.updated_by, updated_at=e.updated_at,
        )

    by_field: dict[str, dict[str, DatasetValueMap]] = {k: {} for k in keys}
    for e in entries:
        by_field[e.field_key][e.source_value] = e

    out: list[FieldMap] = []
    for f in listed:
        r = resolved[f.key]
        field_entries = by_field[f.key]
        if r.constant is not None:
            values = [r.constant]
            counts = {r.constant: metadata.n_obs if metadata else None}
            known = True
        else:
            fact = facts.get(r.column)
            # Values not recorded (older harvest): nothing to judge drift against.
            known = fact is not None
            values = list(fact["values"]) if known else []
            counts = (fact.get("counts") or {}) if known else {}
        rows = [ValueRow(value=v, cells=counts.get(v),
                         entry=entry(field_entries[v]) if v in field_entries else None)
                for v in values]
        present = set(values) | kept.get(f.key, set())
        orphaned = [ValueRow(value=v, cells=None, entry=entry(e))
                    for v, e in sorted(field_entries.items()) if known and v not in present]
        statuses = [row.entry.status if row.entry else None for row in rows]
        ref = field_reference(f.key)
        ontologies = list(ref.ontologies) if ref else []
        names = [_release_name(active[o]) for o in ontologies if o in active]
        out.append(FieldMap(
            field=f.key, column=r.column, constant=r.constant, ontologies=ontologies,
            release=", ".join(names) or None,
            placeholders=list(ref.placeholders) if ref else [],
            values=rows, orphaned=orphaned,
            counts=MapCounts(
                mapped=statuses.count("confirmed"), suggested=statuses.count("suggested"),
                unmapped=statuses.count(None),
                flagged=sum(1 for row in rows if row.entry and row.entry.flag),
            ),
        ))
    return ValueMapResponse(fields=out, recorded=bool(facts))


def _history_row(h: DatasetValueMapHistory) -> HistoryRow:
    return HistoryRow(
        batch_id=h.batch_id, field=h.field_key, value=h.source_value,
        old_target=h.old_target, old_status=h.old_status,
        new_target=h.new_target, new_status=h.new_status,
        action=h.action, actor=h.actor, at=h.at,
    )


async def list_batches(
    db: AsyncSession, dataset_id: uuid.UUID, *, limit: int, before: datetime | None,
) -> list[HistoryBatch]:
    """A dataset's history batches, newest first; `before` (naive UTC) pages by batch time."""
    H = DatasetValueMapHistory
    at = func.max(H.at)
    # One request is one batch; a batch whose rows have different actions reads "mixed".
    action = case((func.count(distinct(H.action)) > 1, "mixed"), else_=func.min(H.action))
    query = (select(H.batch_id, action, func.min(H.actor), at, func.count())
             .where(H.dataset_id == dataset_id).group_by(H.batch_id))
    if before is not None:
        query = query.having(at < before)
    summaries = (await db.exec(query.order_by(at.desc(), func.max(H.id).desc()).limit(limit))).all()
    if not summaries:
        return []
    ids = [s[0] for s in summaries]
    field_keys: dict[uuid.UUID, list[str]] = {i: [] for i in ids}
    for batch_id, key in (await db.exec(
            select(H.batch_id, H.field_key).where(col(H.batch_id).in_(ids))
            .distinct().order_by(H.field_key))).all():
        field_keys[batch_id].append(key)
    numbered = (select(H.id, func.row_number().over(partition_by=H.batch_id, order_by=H.id).label("n"))
                .where(col(H.batch_id).in_(ids)).subquery())
    first = (await db.exec(select(H).join(numbered, col(H.id) == numbered.c.id)
                           .where(numbered.c.n <= HISTORY_ROWS_PER_BATCH).order_by(H.id))).all()
    rows: dict[uuid.UUID, list[HistoryRow]] = {i: [] for i in ids}
    for h in first:
        rows[h.batch_id].append(_history_row(h))
    return [
        HistoryBatch(batch_id=b, action=action, actor=actor, at=last, field_keys=field_keys[b],
                     count=count, rows=rows[b])
        for b, action, actor, last, count in summaries
    ]


async def value_history(
    db: AsyncSession, dataset_id: uuid.UUID, field_key: str, value: str,
) -> list[HistoryRow]:
    """Every history row of one entry, newest first."""
    H = DatasetValueMapHistory
    rows = (await db.exec(select(H).where(
        H.dataset_id == dataset_id, H.field_key == field_key, H.source_value == value,
    ).order_by(col(H.at).desc(), col(H.id).desc()))).all()
    return [_history_row(h) for h in rows]
