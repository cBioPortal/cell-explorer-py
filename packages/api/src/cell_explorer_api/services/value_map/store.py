"""Validated writes to a dataset's value map, each logged to the append-only history."""

import asyncio
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Literal

from sqlmodel import col, delete, select
from sqlmodel.ext.asyncio.session import AsyncSession

from cell_explorer_api.db.models import DatasetValueMap, DatasetValueMapHistory, utcnow
from cell_explorer_api.reference.fields import field_reference
from cell_explorer_api.reference.search import allowed_term
from cell_explorer_api.reference.terms import _dialect_insert, active_release, ensure_terms
from cell_explorer_api.services.value_map.suggest import SOURCE_RANK, suggest

_BOOLEANS = ("true", "false")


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


async def validate_target(db: AsyncSession, field_key: str, target: str) -> int | None:
    """The release id of an allowed target (None for placeholders and booleans).

    Loads the term and its ancestors into the catalog. Raises InvalidTarget otherwise.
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
    await ensure_terms(db, entry.ontology, [target])
    return (await active_release(db, "ontology", entry.ontology)).id


async def _validated(db: AsyncSession, changes: Sequence[Change]) -> dict[tuple[str, str], int | None]:
    releases: dict[tuple[str, str], int | None] = {}
    for change in changes:
        if change.target is None or (change.field_key, change.target) in releases:
            continue
        try:
            releases[(change.field_key, change.target)] = await validate_target(
                db, change.field_key, change.target)
        except InvalidTarget as e:
            raise InvalidTarget(change.field_key, change.source_value, change.target) from e
    return releases


async def _current(db: AsyncSession, dataset_id: uuid.UUID, change: Change) -> DatasetValueMap | None:
    return (await db.exec(select(DatasetValueMap).where(
        DatasetValueMap.dataset_id == dataset_id,
        DatasetValueMap.field_key == change.field_key,
        DatasetValueMap.source_value == change.source_value,
    ).execution_options(populate_existing=True))).first()  # upserts bypass the identity map


async def apply_changes(
    db: AsyncSession, dataset_id: uuid.UUID, changes: Sequence[Change], *, actor: str, action: str,
) -> tuple[uuid.UUID, list[Change]]:
    """Write the changes and one history row each, all under one batch id.

    Every target is validated first; any InvalidTarget raises with nothing
    written. Unchanged entries are skipped. Flushes; the caller commits.
    """
    releases = await _validated(db, changes)
    batch_id = uuid.uuid4()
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
    id_pairs: Mapping[str, Sequence[str]] | None, *, actor: str,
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
    batch_id, applied = await apply_changes(db, dataset_id, changes, actor=actor, action="suggest")
    return batch_id, len(applied)
