"""Find datasets by ontology term: per term, the cells whose value map entry targets it.

An entry matches a term when its target is the term or, in the entry's own release,
a descendant of it (`term_ancestors` has no self rows). Only entries for a field the
dataset's active store currently feeds count, and only for a value that store
recorded (orphaned entries are ignored); when the field's values were never
recorded the entry still counts, with unknown cells. Placeholders never match.
"""

import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field

from pydantic import BaseModel
from sqlalchemy import Row, and_
from sqlmodel import col, select
from sqlmodel.ext.asyncio.session import AsyncSession

from cell_explorer_api.db.models import (
    Collection,
    Dataset,
    DatasetStore,
    DatasetStoreMetadata,
    DatasetValueMap,
    OntologyTerm,
    ReferenceRelease,
    TermAncestor,
)
from cell_explorer_api.reference.fields import ORGANISM_LABELS, field_reference
from cell_explorer_api.services.conformance import conformance_many, load_active_stores
from cell_explorer_api.services.fields import load_all_bindings, load_fields, resolve_for_dataset
from cell_explorer_api.services.lineage import load_lineage
from cell_explorer_api.services.value_map.view import mapped_fields


class TermLabel(BaseModel):
    term_id: str
    label: str | None


class TermHit(BaseModel):
    cells: int | None  # None: some matched value has no recorded count
    values: list[str]
    suggested: bool  # any counted entry was suggested


class TermSearchDataset(BaseModel):
    slug: str
    name: str
    collection: str | None  # collection name
    is_public: bool
    primary_status: str
    derived_from: list[str]
    level: str
    per_term: dict[str, TermHit]


class TermSearchResult(BaseModel):
    terms: list[TermLabel]
    datasets: list[TermSearchDataset]


@dataclass
class _Acc:
    cells: int | None = 0
    values: set[str] = field(default_factory=set)
    suggested: bool = False


async def _labels(db: AsyncSession, ids: list[str]) -> list[TermLabel]:
    """Each id's label from any loaded release, the active one first; organisms by name."""
    rows = (await db.exec(
        select(OntologyTerm.term_id, OntologyTerm.label, ReferenceRelease.active)
        .join(ReferenceRelease, ReferenceRelease.id == OntologyTerm.release_id)
        .where(col(OntologyTerm.term_id).in_(ids))
        .order_by(col(ReferenceRelease.active).asc(), col(OntologyTerm.release_id).asc())
    )).all()
    found = {term_id: label for term_id, label, _ in rows}  # later (active) rows win
    return [TermLabel(term_id=t, label=ORGANISM_LABELS.get(t) or found.get(t)) for t in ids]


async def _matches(
    db: AsyncSession, ids: list[str], include_suggested: bool,
) -> dict[uuid.UUID, list[tuple[Row, str]]]:
    """(entry, requested term) pairs per dataset: exact targets and own-release descendants.

    Entries are plain rows (id, dataset_id, field_key, source_value, status, target).
    """
    M = DatasetValueMap
    statuses = ["confirmed", "suggested"] if include_suggested else ["confirmed"]
    entry = (M.id, M.dataset_id, M.field_key, M.source_value, M.status, M.target)
    exact = select(*entry, M.target).where(col(M.status).in_(statuses), col(M.target).in_(ids))
    below = (
        select(*entry, TermAncestor.ancestor_id)
        .join(TermAncestor, and_(TermAncestor.release_id == M.release_id,
                                 TermAncestor.term_id == M.target))
        .where(col(M.status).in_(statuses), col(TermAncestor.ancestor_id).in_(ids))
    )
    conn = await db.connection()  # plain rows: no ORM objects for thousands of matches
    out: dict[uuid.UUID, list[tuple[Row, str]]] = {}
    seen: set[tuple[int, str]] = set()
    for row in [*(await conn.execute(exact)).all(), *(await conn.execute(below)).all()]:
        term = row[-1]
        ref = field_reference(row.field_key)
        if (ref is not None and row.target in ref.placeholders) or (row.id, term) in seen:
            continue
        seen.add((row.id, term))
        out.setdefault(row.dataset_id, []).append((row, term))
    return out


async def search_datasets(
    db: AsyncSession, term_ids: Sequence[str], include_suggested: bool,
) -> TermSearchResult:
    """Datasets where every requested term matches at least one current value; sorted by name."""
    ids = list(dict.fromkeys(term_ids))
    terms = await _labels(db, ids)
    matches = await _matches(db, ids, include_suggested)
    wanted = set(ids)
    # Cheap AND before loading stores; recounted below once orphans are dropped.
    candidates = [d for d, pairs in matches.items() if {t for _, t in pairs} >= wanted]
    if not candidates:
        return TermSearchResult(terms=terms, datasets=[])

    datasets = (await db.exec(
        select(Dataset, Collection.name)
        .outerjoin(Collection, Collection.id == Dataset.collection_id)
        .where(col(Dataset.id).in_(candidates))
    )).all()
    stores = await load_active_stores(db, candidates)
    fields = await load_fields(db)
    bindings = await load_all_bindings(db, candidates)

    # (dataset, collection name, active store, its metadata, per-term hits)
    listed: list[tuple[Dataset, str | None, DatasetStore, DatasetStoreMetadata,
                       dict[str, TermHit]]] = []
    for dataset, collection in datasets:
        store, md = stores.get(dataset.id, (None, None))
        if store is None or md is None:
            continue  # no active store, or never harvested: nothing to count against
        resolved = resolve_for_dataset(md, bindings[dataset.id], fields)
        usable = {f.key: resolved[f.key] for f in mapped_fields(resolved, fields)}
        facts = md.value_facts or {}
        acc: dict[str, _Acc] = {}
        for entry, term in matches[dataset.id]:
            r = usable.get(entry.field_key)
            if r is None:
                continue  # field not fed by this store
            if r.constant is not None:
                if entry.source_value != r.constant:
                    continue
                cells = md.n_obs
            else:
                fact = facts.get(r.column)
                if fact is None:
                    cells = None  # values not recorded: the entry counts, cells unknown
                elif entry.source_value not in fact["values"]:
                    continue  # orphaned
                else:
                    cells = (fact.get("counts") or {}).get(entry.source_value)
            a = acc.setdefault(term, _Acc())
            a.cells = None if a.cells is None or cells is None else a.cells + cells
            a.values.add(entry.source_value)
            a.suggested = a.suggested or entry.status == "suggested"
        if set(acc) != wanted:
            continue
        per_term = {t: TermHit(cells=acc[t].cells, values=sorted(acc[t].values),
                               suggested=acc[t].suggested) for t in ids}
        listed.append((dataset, collection, store, md, per_term))

    lineage = await load_lineage(db, [d.id for d, *_ in listed])
    assessed = await conformance_many(db, [(store, md) for _, _, store, md, _ in listed], fields, bindings)
    out = []
    for dataset, collection, store, md, per_term in listed:
        level = assessed[dataset.id].conformance.level
        out.append(TermSearchDataset(
            slug=dataset.slug, name=dataset.name, collection=collection,
            is_public=dataset.is_public, primary_status=dataset.primary_status,
            derived_from=lineage.get(dataset.id, []), level=level, per_term=per_term,
        ))
    out.sort(key=lambda d: (d.name.casefold(), d.slug))
    return TermSearchResult(terms=terms, datasets=out)
