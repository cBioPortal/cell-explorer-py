"""Validated writes to a dataset's value map, each logged to the append-only history."""

import asyncio
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from sqlmodel import col, delete, select
from sqlmodel.ext.asyncio.session import AsyncSession

from cell_explorer_api.db.models import (
    DatasetFieldBinding, DatasetStore, DatasetValueMap, DatasetValueMapHistory, utcnow,
)
from cell_explorer_api.reference.fields import field_reference
from cell_explorer_api.reference.search import allowed_term
from cell_explorer_api.reference.terms import _dialect_insert, active_release, ensure_terms
from cell_explorer_api.services.value_map.suggest import SOURCE_RANK, suggest

_BOOLEANS = ("true", "false")

# History action of the map side of a constant set on Field mapping. Undo and
# restore leave such entries alone: reverting them would not revert the binding.
CONSTANT_ACTION = "constant"
ON_FIELD_MAPPING = "set on Field mapping"


@dataclass(frozen=True)
class Change:
    """One entry to write; `target` None clears it."""

    field_key: str
    source_value: str
    target: str | None
    status: Literal["suggested", "confirmed"] | None
    source: str | None = None


class InvalidTarget(ValueError):
    def __init__(self, field_key: str, source_value: str, target: str):
        super().__init__(f"{target!r} is not allowed for {field_key}")
        self.field_key = field_key
        self.source_value = source_value
        self.target = target


async def check_target(field_key: str, target: str) -> str | None:
    """The ontology an allowed target is loaded from (None for placeholders, booleans, organism ids).

    Raises InvalidTarget for anything else. Reads only the field's cached
    term index, never an ontology file, so it is cheap per target.
    """
    invalid = InvalidTarget(field_key, "", target)
    if field_key == "is_primary":
        if target in _BOOLEANS:
            return None
        raise invalid
    ref = field_reference(field_key)
    if ref is None:
        raise invalid
    if target in ref.placeholders:
        return None
    entry = await asyncio.to_thread(allowed_term, field_key, target)
    if entry is None:
        raise invalid
    if not ref.ontologies:
        return None  # organism: a fixed list of ids, no ontology file to load from
    return entry.ontology


def has_terms(field_key: str) -> bool:
    """Whether the field's values map to terms (an ontology, a fixed id list, or true/false)."""
    return field_key == "is_primary" or field_reference(field_key) is not None


async def term_label(field_key: str, term: str) -> str:
    """The label a constant takes for an allowed `term`: the term's own, or the placeholder or boolean itself.

    Raises InvalidTarget for anything `check_target` refuses.
    """
    ontology = await check_target(field_key, term)
    if field_key == "is_primary" or (ontology is None and term in field_reference(field_key).placeholders):
        return term
    entry = await asyncio.to_thread(allowed_term, field_key, term)
    return entry.label


async def _validated(db: AsyncSession, changes: Sequence[Change]) -> dict[tuple[str, str], int | None]:
    """Each target's release id; loads the terms with one `ensure_terms` per ontology."""
    ontologies: dict[tuple[str, str], str | None] = {}
    for change in changes:
        key = (change.field_key, change.target)
        if change.target is None or key in ontologies:
            continue
        try:
            ontologies[key] = await check_target(change.field_key, change.target)
        except InvalidTarget as e:
            raise InvalidTarget(change.field_key, change.source_value, change.target) from e
    by_ontology: dict[str, list[str]] = {}
    for (_, target), ontology in ontologies.items():
        if ontology is not None:
            by_ontology.setdefault(ontology, []).append(target)
    release_ids: dict[str, int] = {}
    for ontology, term_ids in by_ontology.items():
        await ensure_terms(db, ontology, term_ids)
        release_ids[ontology] = (await active_release(db, "ontology", ontology)).id
    return {key: release_ids[o] if o is not None else None for key, o in ontologies.items()}


async def _current(db: AsyncSession, dataset_id: uuid.UUID, change: Change) -> DatasetValueMap | None:
    return (await db.exec(select(DatasetValueMap).where(
        DatasetValueMap.dataset_id == dataset_id,
        DatasetValueMap.field_key == change.field_key,
        DatasetValueMap.source_value == change.source_value,
    ).execution_options(populate_existing=True))).first()  # upserts bypass the identity map


async def apply_changes(
    db: AsyncSession, dataset_id: uuid.UUID, changes: Sequence[Change], *, actor: str, action: str,
    batch_id: uuid.UUID | None = None,
) -> tuple[uuid.UUID, list[Change]]:
    """Write the changes and one history row each, all under one batch id.

    Pass `batch_id` to add to a batch another call started (one request, one
    batch); else a new one is made. Every target is validated first; any
    InvalidTarget raises with nothing written. Unchanged entries are skipped.
    Flushes; the caller commits.
    """
    releases = await _validated(db, changes)
    batch_id = batch_id or uuid.uuid4()
    insert = _dialect_insert(db)
    applied: list[Change] = []
    for change in changes:
        current = await _current(db, dataset_id, change)
        if change.target is None:
            if current is None:
                continue
            await db.exec(delete(DatasetValueMap).where(col(DatasetValueMap.id) == current.id))
            release_id = current.release_id
        else:
            same_target = current is not None and current.target == change.target
            if same_target and current.status == change.status and (
                    change.source is None or change.source == current.suggestion_source):
                continue
            # A confirm of the same target keeps where the value came from.
            source = current.suggestion_source if same_target and change.source is None else change.source
            release_id = releases[(change.field_key, change.target)]
            now = utcnow()
            values = {
                "dataset_id": dataset_id, "field_key": change.field_key,
                "source_value": change.source_value, "target": change.target,
                "status": change.status, "suggestion_source": source,
                "release_id": release_id, "updated_by": actor, "updated_at": now,
            }
            await db.exec(insert(DatasetValueMap.__table__).values(values).on_conflict_do_update(
                index_elements=["dataset_id", "field_key", "source_value"],
                set_={k: values[k] for k in (
                    "target", "status", "suggestion_source", "release_id", "updated_by", "updated_at")},
            ))
        db.add(DatasetValueMapHistory(
            batch_id=batch_id, dataset_id=dataset_id, field_key=change.field_key,
            source_value=change.source_value,
            old_target=current.target if current else None,
            old_status=current.status if current else None,
            new_target=change.target, new_status=change.status if change.target else None,
            release_id=release_id, action=action, actor=actor, at=utcnow(),
        ))
        applied.append(change)
    await db.flush()
    return batch_id, applied


async def apply_suggestions(
    db: AsyncSession, dataset_id: uuid.UUID, field_key: str, values: Sequence[str],
    id_pairs: Mapping[str, Sequence[str]] | None, *, actor: str, batch_id: uuid.UUID | None = None,
) -> tuple[uuid.UUID, int]:
    """Record automatic suggestions; never touches a confirmed entry or a better-sourced suggestion."""
    found = await asyncio.to_thread(suggest, field_key, list(values), id_pairs)
    changes: list[Change] = []
    for value, suggestion in found.items():
        current = await _current(db, dataset_id, Change(field_key, value, None, None))
        if current is not None:
            if current.status == "confirmed":
                continue
            rank = SOURCE_RANK.get(current.suggestion_source or "", len(SOURCE_RANK))
            if SOURCE_RANK[suggestion.source] >= rank:
                continue
        changes.append(Change(field_key, value, suggestion.target, "suggested", suggestion.source))
    batch_id, applied = await apply_changes(
        db, dataset_id, changes, actor=actor, action="suggest", batch_id=batch_id)
    return batch_id, len(applied)


@dataclass(frozen=True)
class Skipped:
    """An entry an undo or restore left alone, and why."""

    field_key: str
    source_value: str
    reason: str


async def _revert(
    db: AsyncSession, dataset_id: uuid.UUID, wanted: Sequence[Change], skipped: list[Skipped],
    *, actor: str, action: str,
) -> uuid.UUID | None:
    """Apply the wanted entries, moving any whose target is no longer allowed to `skipped`."""
    allowed: list[Change] = []
    for change in wanted:
        if change.target is not None:
            try:
                await check_target(change.field_key, change.target)
            except InvalidTarget:
                skipped.append(Skipped(change.field_key, change.source_value, "no longer allowed"))
                continue
        allowed.append(change)
    if not allowed:
        return None
    batch_id, applied = await apply_changes(db, dataset_id, allowed, actor=actor, action=action)
    return batch_id if applied else None


async def _current_state(
    db: AsyncSession, dataset_id: uuid.UUID, field_key: str | None = None,
) -> dict[tuple[str, str], tuple[str, str]]:
    query = select(DatasetValueMap).where(DatasetValueMap.dataset_id == dataset_id)
    if field_key is not None:
        query = query.where(DatasetValueMap.field_key == field_key)
    rows = (await db.exec(query.execution_options(populate_existing=True))).all()
    return {(e.field_key, e.source_value): (e.target, e.status) for e in rows}


async def _constant_values(db: AsyncSession, dataset_id: uuid.UUID) -> set[tuple[str, str]]:
    """(field, value) of every constant set on any version of the dataset."""
    rows = (await db.exec(
        select(DatasetFieldBinding.field_key, DatasetFieldBinding.constant)
        .join(DatasetStore, col(DatasetStore.id) == DatasetFieldBinding.store_id)
        .where(DatasetStore.dataset_id == dataset_id, col(DatasetFieldBinding.constant).is_not(None))
    )).all()
    return {(f, c) for f, c in rows}


async def undo_batch(
    db: AsyncSession, dataset_id: uuid.UUID, batch_id: uuid.UUID, *, actor: str,
) -> tuple[uuid.UUID | None, list[Skipped]]:
    """Put back the old side of every entry the batch changed, unless it has changed again since.

    Raises LookupError if the dataset has no such batch. The old side's
    suggestion source is not in the history, so it is not restored.
    """
    rows = (await db.exec(select(DatasetValueMapHistory).where(
        DatasetValueMapHistory.dataset_id == dataset_id, DatasetValueMapHistory.batch_id == batch_id,
    ).order_by(col(DatasetValueMapHistory.at).desc(), col(DatasetValueMapHistory.id).desc()))).all()
    if not rows:
        raise LookupError(f"no batch {batch_id} for this dataset")
    current = await _current_state(db, dataset_id)
    skipped: list[Skipped] = []
    wanted: list[Change] = []
    for row in rows:
        key = (row.field_key, row.source_value)
        if row.action == CONSTANT_ACTION:
            skipped.append(Skipped(row.field_key, row.source_value, ON_FIELD_MAPPING))
            continue
        if current.get(key) != ((row.new_target, row.new_status) if row.new_target is not None else None):
            skipped.append(Skipped(row.field_key, row.source_value, "changed since"))
            continue
        wanted.append(Change(row.field_key, row.source_value, row.old_target, row.old_status))
    return await _revert(db, dataset_id, wanted, skipped, actor=actor, action="undo"), skipped


async def restore_as_of(
    db: AsyncSession, dataset_id: uuid.UUID, at: datetime, *, field_key: str | None = None, actor: str,
) -> tuple[uuid.UUID | None, list[Skipped]]:
    """Make the map (or one field of it) match its state at `at`, as new history.

    The state at `at` is the new side of each entry's last history row up to
    then; an entry with no such row did not exist.
    """
    query = select(DatasetValueMapHistory).where(
        DatasetValueMapHistory.dataset_id == dataset_id, DatasetValueMapHistory.at <= at)
    if field_key is not None:
        query = query.where(DatasetValueMapHistory.field_key == field_key)
    rows = (await db.exec(query.order_by(col(DatasetValueMapHistory.at), col(DatasetValueMapHistory.id)))).all()
    past: dict[tuple[str, str], tuple[str, str] | None] = {
        (r.field_key, r.source_value): (r.new_target, r.new_status) if r.new_target is not None else None
        for r in rows}
    current = await _current_state(db, dataset_id, field_key)
    constants = await _constant_values(db, dataset_id)
    skipped: list[Skipped] = []
    wanted: list[Change] = []
    for key in sorted(past.keys() | current.keys()):
        if past.get(key) == current.get(key):
            continue
        if key in constants:
            skipped.append(Skipped(key[0], key[1], ON_FIELD_MAPPING))
            continue
        wanted.append(Change(key[0], key[1], *(past.get(key) or (None, None))))
    return await _revert(db, dataset_id, wanted, skipped, actor=actor, action="restore"), skipped
