"""Admin per-dataset value map: view with drift and flags, writes, suggestions, history, undo/restore.

Writes flush in the service; each route commits once. One request is one
history batch: a PUT mixing sets and clears, or suggestions for every field,
writes all its rows under one batch id (each row keeps its own action), so
one undo reverts the whole request.
"""

import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlmodel import func, select
from sqlmodel.ext.asyncio.session import AsyncSession

from cell_explorer_api.auth.admin import AdminActor, require_admin
from cell_explorer_api.db import get_db
from cell_explorer_api.db.models import (
    Dataset,
    DatasetStore,
    DatasetStoreMetadata,
    DatasetValueMap,
    DatasetValueMapHistory,
)
from cell_explorer_api.reference.terms import ReleaseMismatchError, UnknownTermError
from cell_explorer_api.services.conformance import Conformance, conformance
from cell_explorer_api.services.dataset_stores import get_active_store, store_of
from cell_explorer_api.services.fields import (
    FieldDef,
    Resolved,
    load_fields,
    load_store_bindings,
    load_store_id_columns,
    resolve_for_dataset,
)
from cell_explorer_api.services.value_map.store import (
    Change,
    InvalidTarget,
    Skipped,
    apply_changes,
    apply_suggestions,
    restore_as_of,
    check_target,
    undo_batch,
)
from cell_explorer_api.services.value_map.view import (
    HistoryBatch,
    HistoryRow,
    ValueMapResponse,
    build_value_map,
    list_batches,
    mapped_fields,
    recorded_values,
    store_values,
    value_history,
)

router = APIRouter(prefix="/admin", tags=["admin"], dependencies=[Depends(require_admin)])


class ValueChange(BaseModel):
    value: str
    target: str | None  # None clears the entry
    status: Literal["confirmed"] = "confirmed"


class ValueChanges(BaseModel):
    changes: list[ValueChange]


class ConfirmRequest(BaseModel):
    values: list[str] | None = None  # None: every suggested entry for a current value of the field


class SuggestRequest(BaseModel):
    field: str | None = None  # None: every listed field


class UndoRequest(BaseModel):
    batch_id: uuid.UUID


class RestoreRequest(BaseModel):
    at: datetime  # naive = UTC
    field: str | None = None  # None: the whole map


class SkippedEntry(BaseModel):
    field: str
    value: str
    reason: str


class BatchResponse(BaseModel):
    batch_id: uuid.UUID | None  # None: nothing changed
    applied: int
    skipped: list[SkippedEntry]


class HistoryResponse(BaseModel):
    batches: list[HistoryBatch]


class ValueHistoryResponse(BaseModel):
    rows: list[HistoryRow]


@dataclass(frozen=True)
class _Context:
    dataset_id: uuid.UUID
    metadata: DatasetStoreMetadata | None
    fields: tuple[FieldDef, ...]
    resolved: dict[str, Resolved]
    live_values: dict[str, set[str]]  # the active store's values, when `store` is another one


async def _dataset(db: AsyncSession, slug: str) -> Dataset:
    dataset = (await db.exec(select(Dataset).where(Dataset.slug == slug))).first()
    if dataset is None:
        raise HTTPException(status_code=404, detail="Dataset not found")
    return dataset


async def _context(db: AsyncSession, slug: str, store_id: uuid.UUID | None) -> _Context:
    """The dataset's map key, and one store's values and links (default: the active store's).

    For a store other than the active one, also the active store's recorded values:
    the map is shared, so an entry the live store still uses is not orphaned.
    """
    dataset = await _dataset(db, slug)
    store = await store_of(db, dataset, store_id)
    fields = await load_fields(db)

    async def values_and_links(s: DatasetStore) -> tuple[DatasetStoreMetadata | None, dict[str, Resolved]]:
        md = await db.get(DatasetStoreMetadata, s.id)
        return md, resolve_for_dataset(md, await load_store_bindings(db, s.id), fields)

    metadata, resolved = await values_and_links(store)
    live_values: dict[str, set[str]] = {}
    if not store.is_active:
        live_md, live_resolved = await values_and_links(await get_active_store(db, dataset.id))
        live_values = store_values(live_md, live_resolved, fields)
    return _Context(dataset.id, metadata, fields, resolved, live_values)


def _schema_field(fields: tuple[FieldDef, ...], key: str) -> FieldDef:
    field = next((f for f in fields if f.key == key and f.kind == "schema"), None)
    if field is None:
        raise HTTPException(status_code=404, detail=f"Field not found: {key}")
    return field


@contextmanager
def _catalog_errors() -> Iterator[None]:
    """Loading terms into the catalog can fail on the release or the term: say which."""
    try:
        yield
    except ReleaseMismatchError as e:
        raise HTTPException(status_code=409, detail=f"ontology release mismatch: {e}") from e
    except UnknownTermError as e:
        raise HTTPException(status_code=422, detail=f"unknown term: {e.term_id}") from e


def _naive_utc(at: datetime) -> datetime:
    if at.tzinfo is None:
        return at
    return at.astimezone(timezone.utc).replace(tzinfo=None)


def _skipped(skipped: list[Skipped]) -> list[SkippedEntry]:
    return [SkippedEntry(field=s.field_key, value=s.source_value, reason=s.reason) for s in skipped]


async def _batch_size(db: AsyncSession, batch_id: uuid.UUID | None) -> int:
    if batch_id is None:
        return 0
    return (await db.exec(select(func.count()).select_from(DatasetValueMapHistory).where(
        DatasetValueMapHistory.batch_id == batch_id))).one()


@router.get("/datasets/{slug}/value-map")
async def get_value_map(
    slug: str, store: uuid.UUID | None = Query(default=None), db: AsyncSession = Depends(get_db),
) -> ValueMapResponse:
    """Each bound schema field's recorded values with their entries, orphaned entries and flags."""
    ctx = await _context(db, slug, store)
    return await build_value_map(
        db, ctx.dataset_id, ctx.metadata, ctx.resolved, ctx.fields, kept=ctx.live_values)


@router.put("/datasets/{slug}/value-map/{field}")
async def set_values(
    slug: str, field: str, body: ValueChanges,
    db: AsyncSession = Depends(get_db), actor: AdminActor = Depends(require_admin),
) -> BatchResponse:
    """Set (confirmed) or clear entries, as one batch of `set` and `clear` rows."""
    dataset = await _dataset(db, slug)
    _schema_field(await load_fields(db), field)
    values = [c.value for c in body.changes]
    if len(set(values)) != len(values):
        raise HTTPException(status_code=422, detail="each value may appear only once")
    batch_id, applied = uuid.uuid4(), 0
    for action, changes in (
        ("set", [Change(field, c.value, c.target, c.status) for c in body.changes if c.target is not None]),
        ("clear", [Change(field, c.value, None, None) for c in body.changes if c.target is None]),
    ):
        if not changes:
            continue
        try:
            with _catalog_errors():
                _, done = await apply_changes(
                    db, dataset.id, changes, actor=actor.label, action=action, batch_id=batch_id)
        except InvalidTarget as e:
            raise HTTPException(
                status_code=422,
                detail=f"{e.target!r} is not allowed for {e.field_key} (value {e.source_value!r})",
            ) from e
        applied += len(done)
    await db.commit()
    return BatchResponse(batch_id=batch_id if applied else None, applied=applied, skipped=[])


@router.post("/datasets/{slug}/value-map/{field}/confirm")
async def confirm_suggestions(
    slug: str, field: str, body: ConfirmRequest,
    store: uuid.UUID | None = Query(default=None),
    db: AsyncSession = Depends(get_db), actor: AdminActor = Depends(require_admin),
) -> BatchResponse:
    """Confirm the field's suggested entries (those named, or all for its current values).

    With no values named, only suggestions for the values the field has now
    (recorded values, or its constant) are confirmed: orphaned ones are left.
    A suggested target no longer allowed (e.g. after a release upgrade) is
    skipped and reported. Other entries are left alone. `store` picks whose
    values count as current (default: the active store's).
    """
    ctx = await _context(db, slug, store)
    _schema_field(ctx.fields, field)
    suggested = (await db.exec(select(DatasetValueMap).where(
        DatasetValueMap.dataset_id == ctx.dataset_id, DatasetValueMap.field_key == field,
        DatasetValueMap.status == "suggested",
    ))).all()
    if body.values is not None:
        wanted = set(body.values)
    else:
        listed = {f.key for f in mapped_fields(ctx.resolved, ctx.fields)}
        facts = (ctx.metadata.value_facts if ctx.metadata is not None else None) or {}
        recorded = recorded_values(ctx.resolved[field], facts, None) if field in listed else None
        wanted = set(recorded[0]) if recorded is not None else set()
    changes: list[Change] = []
    skipped: list[Skipped] = []
    allowed: dict[str, bool] = {}
    for e in suggested:
        if e.source_value not in wanted:
            continue
        if e.target not in allowed:
            try:
                await check_target(field, e.target)
                allowed[e.target] = True
            except InvalidTarget:
                allowed[e.target] = False
        if not allowed[e.target]:
            skipped.append(Skipped(field, e.source_value, "no longer allowed"))
            continue
        changes.append(Change(field, e.source_value, e.target, "confirmed", None))
    done: list[Change] = []
    batch_id = None
    if changes:
        with _catalog_errors():
            batch_id, done = await apply_changes(
                db, ctx.dataset_id, changes, actor=actor.label, action="confirm")
        await db.commit()
    return BatchResponse(batch_id=batch_id if done else None, applied=len(done), skipped=_skipped(skipped))


@router.post("/datasets/{slug}/value-map/suggest")
async def suggest_values(
    slug: str, body: SuggestRequest,
    store: uuid.UUID | None = Query(default=None),
    db: AsyncSession = Depends(get_db), actor: AdminActor = Depends(require_admin),
) -> BatchResponse:
    """Suggest targets for one store's recorded values (default: the active store's), as one batch."""
    ctx = await _context(db, slug, store)
    listed = mapped_fields(ctx.resolved, ctx.fields)
    if body.field is not None:
        _schema_field(ctx.fields, body.field)
        listed = [f for f in listed if f.key == body.field]
    facts = (ctx.metadata.value_facts if ctx.metadata is not None else None) or {}
    id_columns = await load_store_id_columns(db, ctx.metadata.store_id) if ctx.metadata is not None else {}
    batch_id, applied = uuid.uuid4(), 0
    for f in listed:
        recorded = recorded_values(ctx.resolved[f.key], facts, id_columns.get(f.key))
        if recorded is None:
            continue  # values not recorded yet
        values, id_pairs = recorded
        with _catalog_errors():
            _, n = await apply_suggestions(
                db, ctx.dataset_id, f.key, values, id_pairs, actor=actor.label, batch_id=batch_id)
        applied += n
    await db.commit()
    return BatchResponse(batch_id=batch_id if applied else None, applied=applied, skipped=[])


@router.get("/datasets/{slug}/value-map/history")
async def get_history(
    slug: str,
    limit: int = Query(50, ge=1, le=200),
    before: datetime | None = None,
    db: AsyncSession = Depends(get_db),
) -> HistoryResponse:
    """The dataset's map batches, newest first; page with `before` = the last batch's `at`."""
    dataset = await _dataset(db, slug)
    batches = await list_batches(
        db, dataset.id, limit=limit, before=_naive_utc(before) if before else None)
    return HistoryResponse(batches=batches)


@router.get("/datasets/{slug}/value-map/{field}/history")
async def get_value_history(
    slug: str, field: str, value: str, db: AsyncSession = Depends(get_db),
) -> ValueHistoryResponse:
    """Every change to one value's entry, newest first."""
    dataset = await _dataset(db, slug)
    _schema_field(await load_fields(db), field)
    return ValueHistoryResponse(rows=await value_history(db, dataset.id, field, value))


@router.post("/datasets/{slug}/value-map/undo")
async def undo(
    slug: str, body: UndoRequest,
    db: AsyncSession = Depends(get_db), actor: AdminActor = Depends(require_admin),
) -> BatchResponse:
    """Undo a batch; entries changed since are skipped and reported."""
    dataset = await _dataset(db, slug)
    try:
        with _catalog_errors():
            batch_id, skipped = await undo_batch(db, dataset.id, body.batch_id, actor=actor.label)
    except LookupError as e:
        raise HTTPException(status_code=404, detail="Batch not found") from e
    applied = await _batch_size(db, batch_id)
    await db.commit()
    return BatchResponse(batch_id=batch_id, applied=applied, skipped=_skipped(skipped))


@router.post("/datasets/{slug}/value-map/restore")
async def restore(
    slug: str, body: RestoreRequest,
    db: AsyncSession = Depends(get_db), actor: AdminActor = Depends(require_admin),
) -> BatchResponse:
    """Make the map (or one field of it) what it was at `at`, as a new batch."""
    dataset = await _dataset(db, slug)
    if body.field is not None:
        _schema_field(await load_fields(db), body.field)
    with _catalog_errors():
        batch_id, skipped = await restore_as_of(
            db, dataset.id, _naive_utc(body.at), field_key=body.field, actor=actor.label)
    applied = await _batch_size(db, batch_id)
    await db.commit()
    return BatchResponse(batch_id=batch_id, applied=applied, skipped=_skipped(skipped))


@router.get("/datasets/{slug}/conformance", response_model=Conformance)
async def get_conformance(
    slug: str, store: uuid.UUID | None = Query(default=None),
    db: AsyncSession = Depends(get_db),
) -> Conformance:
    dataset = await _dataset(db, slug)
    chosen = await store_of(db, dataset, store)
    metadata = await db.get(DatasetStoreMetadata, chosen.id)
    fields = await load_fields(db)
    bindings = await load_store_bindings(db, chosen.id)
    return await conformance(db, dataset, chosen, metadata, fields, bindings)
