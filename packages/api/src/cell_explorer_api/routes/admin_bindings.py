"""Admin per-dataset field bindings: set what feeds a field, list unbound columns."""

import uuid
from collections import Counter
from collections.abc import Collection, Mapping
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from cell_explorer_api.auth.admin import AdminActor, require_admin
from cell_explorer_api.db import get_db
from cell_explorer_api.db.models import (
    Dataset,
    DatasetFieldBinding,
    DatasetStore,
    DatasetStoreMetadata,
    Datasource,
    utcnow,
)
from cell_explorer_api.services.dataset_stores import ACTIVE_STORE_JOIN, store_of
from cell_explorer_api.services.fields import (
    Resolved,
    column_facts,
    is_eligible,
    load_all_bindings,
    load_fields,
    load_store_bindings,
    load_store_id_columns,
    resolve_for_dataset,
)
from cell_explorer_api.services.metadata_harvest import open_store_zarr, pair_field_ids
from cell_explorer_api.services.value_map.store import (
    CONSTANT_ACTION, Change, InvalidTarget, apply_changes, has_terms, term_label,
)
from cell_explorer_api.services.value_map.view import (
    ConstantKey, constant_keys, load_constant_terms, still_recorded,
)
from cell_explorer_api.routes.admin_value_map import catalog_errors

router = APIRouter(prefix="/admin", tags=["admin"], dependencies=[Depends(require_admin)])

CONSTANT_MAX = 200


class FieldBindingResponse(BaseModel):
    field: str
    state: Literal["auto", "column", "constant", "none"]
    column: str | None
    constant: str | None
    values: list[str] | None
    problem: Literal["missing", "ineligible"] | None
    # The administrator-set IDs column; "missing" when this version has no such column.
    id_column: str | None = None
    id_problem: Literal["missing"] | None = None
    # A constant's confirmed term in the dataset's value map.
    constant_term: str | None = None


class BindingUpdate(BaseModel):
    state: Literal["auto", "column", "constant", "none"]
    column: str | None = None
    constant: str | None = None
    # For a field with terms, the constant is picked as a term; its label becomes the constant.
    term: str | None = None


class IdColumnUpdate(BaseModel):
    column: str | None = None


class UnboundColumn(BaseModel):
    name: str
    dataset_count: int


class UnboundColumnsResponse(BaseModel):
    columns: list[UnboundColumn]


def binding_response(
    r: Resolved, id_column: str | None = None, columns: Collection[str] | None = None,
    constant_terms: Mapping[ConstantKey, str] | None = None, dataset_id: uuid.UUID | None = None,
) -> FieldBindingResponse:
    """`columns`: the version's obs column names, None when not harvested (nothing is missing then).

    `constant_terms` (from `load_constant_terms`) with `dataset_id` give a constant its confirmed term.
    """
    term = None
    if r.constant is not None and constant_terms:
        term = constant_terms.get((dataset_id, r.field, r.constant))
    missing = id_column is not None and columns is not None and id_column not in columns
    return FieldBindingResponse(
        field=r.field, state=r.state, column=r.column, constant=r.constant,
        values=r.values, problem=r.problem,
        id_column=id_column, id_problem="missing" if missing else None,
        constant_term=term,
    )


def obs_names(metadata: DatasetStoreMetadata | None) -> set[str] | None:
    """A version's obs column names; None before a successful harvest."""
    if metadata is None or metadata.obs_columns is None:
        return None
    return set(metadata.obs_columns)


async def _store_metadata(db: AsyncSession, store_id: uuid.UUID) -> DatasetStoreMetadata | None:
    return (
        await db.exec(
            select(DatasetStoreMetadata).where(DatasetStoreMetadata.store_id == store_id)
        )
    ).first()


def _invalid(detail: str) -> HTTPException:
    return HTTPException(status_code=422, detail=detail)


@router.put("/datasets/{slug}/fields/{key}")
async def set_binding(
    slug: str,
    key: str,
    body: BindingUpdate,
    store: uuid.UUID | None = Query(default=None),
    db: AsyncSession = Depends(get_db),
    actor: AdminActor = Depends(require_admin),
) -> FieldBindingResponse:
    """Set what feeds `key` on one store (default: the active one).

    On a field with terms a constant is picked as a term: its label is stored
    and the dataset's value map records label -> term, confirmed, in the same
    commit. A constant that goes away takes its map entry with it, unless a
    version of the dataset still records that value.
    """
    dataset = (await db.exec(select(Dataset).where(Dataset.slug == slug))).first()
    if dataset is None:
        raise HTTPException(status_code=404, detail="Dataset not found")
    dataset_id = dataset.id  # commits expire the row
    fields = await load_fields(db)
    field = next((f for f in fields if f.key == key), None)
    if field is None:
        raise HTTPException(status_code=404, detail=f"Field not found: {key}")
    chosen = await store_of(db, dataset, store)
    store_id = chosen.id
    metadata = await _store_metadata(db, store_id)
    stored = await load_store_bindings(db, store_id)

    new: tuple[str | None, str | None] | None  # None: no row (auto)
    if body.state == "auto":
        new = None
    elif body.state == "none":
        new = (None, None)
    elif body.state == "constant" and has_terms(key):
        if not body.term:
            raise _invalid(f"term is required for {field.label}")
        try:
            new = (None, await term_label(key, body.term))
        except InvalidTarget as e:
            raise _invalid(f"{body.term!r} is not allowed for {key}") from e
    elif body.state == "constant":
        if body.term is not None:
            raise _invalid(f"{field.label} has no terms")
        constant = (body.constant or "").strip()
        if not constant:
            raise _invalid("constant is required")
        if len(constant) > CONSTANT_MAX:
            raise _invalid(f"constant must be at most {CONSTANT_MAX} characters")
        new = (None, constant)
    else:
        column = body.column
        if not column:
            raise _invalid("column is required")
        facts = column_facts(metadata.obs_facets if metadata else None)
        if not facts:
            raise _invalid("refresh this dataset's metadata first")
        if column not in {c.name for c in facts if is_eligible(c.name, c.dtype, c.cardinality)}:
            raise _invalid(f"{column} is not a categorical column with at most 1,000 categories")
        labels = {f.key: f.label for f in fields}
        for other_key, (other_column, _) in stored.items():
            if other_key != key and other_column == column:
                raise _invalid(f"{column} already feeds {labels.get(other_key, other_key)}")
        new = (column, None)
        id_column = (await load_store_id_columns(db, store_id)).get(key)
        if (id_column is not None and column != id_column and new != stored.get(key)
                and metadata is not None and column in (metadata.value_facts or {})):
            # The IDs column stays with the field: pair it with the new column now, so
            # Suggest uses the IDs without a refresh. Read before any write (SQLite lock).
            try:
                datasource = await db.get(Datasource, chosen.datasource_id)
                zarr_store = await open_store_zarr(dataset, chosen, datasource)
                await pair_field_ids(metadata, zarr_store, column, id_column)
            except Exception as exc:
                await db.rollback()
                detail = str(exc) if isinstance(exc, ValueError) else f"Could not read {id_column}"
                raise HTTPException(status_code=502, detail=detail) from exc
            db.add(metadata)

    current = stored.get(key)
    changes: list[Change] = []  # the map side, one batch with action CONSTANT_ACTION
    if body.state == "constant" and body.term is not None:
        changes.append(Change(key, new[1], body.term, "confirmed"))
    if new != current:
        row = (
            await db.exec(
                select(DatasetFieldBinding).where(
                    DatasetFieldBinding.store_id == store_id,
                    DatasetFieldBinding.field_key == key,
                )
            )
        ).first()
        if new is None:
            await db.delete(row)
        else:
            if row is None:
                row = DatasetFieldBinding(store_id=store_id, field_key=key)
            row.source_column, row.constant = new
            if row.source_column is None or row.source_column == row.id_column:
                row.id_column = None  # IDs belong to a column, and never the field's own
            db.add(row)
        dataset.updated_at = utcnow()
        db.add(dataset)
        await db.flush()
        old = current[1] if current is not None else None
        if (old is not None and old != (new or (None, None))[1] and has_terms(key)
                and not await still_recorded(db, dataset_id, fields, key, old)):
            changes.append(Change(key, old, None, None))
    if changes:
        await _write_map(db, dataset_id, changes, actor.label)
    if new != current or changes:
        await db.commit()
        if metadata is not None:
            await db.refresh(metadata)  # commit expired it
        stored = await load_store_bindings(db, store_id)
    id_columns = await load_store_id_columns(db, store_id)
    terms = await load_constant_terms(db, constant_keys(dataset_id, stored))
    return binding_response(
        resolve_for_dataset(metadata, stored, fields)[key], id_columns.get(key), obs_names(metadata),
        terms, dataset_id)


async def _write_map(db: AsyncSession, dataset_id: uuid.UUID, changes: list[Change], actor: str) -> None:
    """The value-map side of a constant change, as one batch; the caller commits.

    Its own action, so undo and restore leave it to Field mapping (they cannot revert the binding).
    """
    try:
        with catalog_errors():
            await apply_changes(db, dataset_id, changes, actor=actor, action=CONSTANT_ACTION)
    except InvalidTarget as e:
        await db.rollback()
        raise _invalid(f"{e.target!r} is not allowed for {e.field_key}") from e
    except HTTPException:
        await db.rollback()  # nothing of this save is kept
        raise


@router.put("/datasets/{slug}/fields/{key}/id-column")
async def set_id_column(
    slug: str,
    key: str,
    body: IdColumnUpdate,
    store: uuid.UUID | None = Query(default=None),
    db: AsyncSession = Depends(get_db),
) -> FieldBindingResponse:
    """Set or clear the optional IDs column of `key` on one store (default: the active one).

    Only a field that reads from a column can have one. On an auto field the
    auto-matched column is written as the field's column, so the IDs stay with it.
    """
    dataset = (await db.exec(select(Dataset).where(Dataset.slug == slug))).first()
    if dataset is None:
        raise HTTPException(status_code=404, detail="Dataset not found")
    dataset_id = dataset.id  # commits expire the row
    fields = await load_fields(db)
    field = next((f for f in fields if f.key == key), None)
    if field is None:
        raise HTTPException(status_code=404, detail=f"Field not found: {key}")
    chosen = await store_of(db, dataset, store)
    store_id = chosen.id
    metadata = await _store_metadata(db, store_id)
    stored = await load_store_bindings(db, store_id)
    resolved = resolve_for_dataset(metadata, stored, fields)[key]
    row = (await db.exec(select(DatasetFieldBinding).where(
        DatasetFieldBinding.store_id == store_id, DatasetFieldBinding.field_key == key))).first()

    column = body.column
    if column is not None:
        if resolved.column is None or resolved.problem is not None:
            raise _invalid(f"{field.label} reads from no column")
        facts = {c.name: c for c in column_facts(metadata.obs_facets if metadata else None)}
        if column not in facts or facts[column].dtype != "categorical":
            raise _invalid(f"{column} is not a categorical column in this version")
        if column == resolved.column:
            raise _invalid(f"{column} is the column {field.label} reads from")
    current = row.id_column if row is not None else None
    if column != current:
        source = row.source_column if row is not None else resolved.column
        if metadata is not None and source in (metadata.value_facts or {}):
            # Read now, so Suggest can use the IDs without a refresh; values not recorded
            # yet are paired by the next refresh. Read before any write: SQLite holds its
            # write lock from the first write until commit.
            try:
                zarr_store = None
                if column is not None:
                    datasource = await db.get(Datasource, chosen.datasource_id)
                    zarr_store = await open_store_zarr(dataset, chosen, datasource)
                await pair_field_ids(metadata, zarr_store, source, column)
            except Exception as exc:
                await db.rollback()
                detail = str(exc) if isinstance(exc, ValueError) else f"Could not read {column}"
                raise HTTPException(status_code=502, detail=detail) from exc
            db.add(metadata)
        if row is None:
            row = DatasetFieldBinding(store_id=store_id, field_key=key, source_column=resolved.column)
        row.id_column = column
        db.add(row)
        dataset.updated_at = utcnow()
        db.add(dataset)
        await db.commit()
        if metadata is not None:
            await db.refresh(metadata)  # commit expired it
        stored = await load_store_bindings(db, store_id)
    terms = await load_constant_terms(db, constant_keys(dataset_id, stored))
    return binding_response(
        resolve_for_dataset(metadata, stored, fields)[key], column, obs_names(metadata), terms, dataset_id)


@router.get("/fields/unbound-columns")
async def list_unbound_columns(
    db: AsyncSession = Depends(get_db),
) -> UnboundColumnsResponse:
    """Obs columns no field uses on a dataset, most common first.

    A column used by a resolved binding (explicit or auto, a turned-off filter's
    included) is bound; a binding that cannot be used feeds nothing, so its column
    is unbound. An unbound column is a dataset possibly missing a field value it
    should have.
    """
    rows = (
        await db.exec(
            select(Dataset, DatasetStoreMetadata)
            .join(DatasetStore, ACTIVE_STORE_JOIN)
            .join(DatasetStoreMetadata, DatasetStoreMetadata.store_id == DatasetStore.id)
        )
    ).all()
    fields = await load_fields(db)
    bindings = await load_all_bindings(db, (dataset.id for dataset, _ in rows))
    counts: Counter[str] = Counter()
    for dataset, metadata in rows:
        resolved = resolve_for_dataset(metadata, bindings[dataset.id], fields)
        used = {r.column for r in resolved.values() if r.column is not None and r.problem is None}
        for name in metadata.obs_facets or {}:
            if name not in used:
                counts[name] += 1
    return UnboundColumnsResponse(
        columns=[UnboundColumn(name=n, dataset_count=c) for n, c in counts.most_common()]
    )
