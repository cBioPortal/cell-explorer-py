"""Admin per-dataset field bindings: set what feeds a field, list unbound columns."""

import uuid
from collections import Counter
from collections.abc import Sequence
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from cell_explorer_api.auth.admin import require_admin
from cell_explorer_api.db import get_db
from cell_explorer_api.db.models import (
    Dataset,
    DatasetFieldBinding,
    DatasetStore,
    DatasetStoreMetadata,
    utcnow,
)
from cell_explorer_api.services.dataset_stores import ACTIVE_STORE_JOIN, get_active_store
from cell_explorer_api.services.fields import (
    ColumnFacts,
    FieldDef,
    Resolved,
    column_facts,
    is_eligible,
    load_bindings,
    load_fields,
    resolve_bindings,
)

router = APIRouter(prefix="/admin", tags=["admin"], dependencies=[Depends(require_admin)])

CONSTANT_MAX = 200


class FieldBindingResponse(BaseModel):
    field: str
    state: Literal["auto", "column", "constant", "none"]
    column: str | None
    constant: str | None
    values: list[str] | None
    problem: Literal["missing", "ineligible"] | None


class BindingUpdate(BaseModel):
    state: Literal["auto", "column", "constant", "none"]
    column: str | None = None
    constant: str | None = None


class UnboundColumn(BaseModel):
    name: str
    dataset_count: int


class UnboundColumnsResponse(BaseModel):
    columns: list[UnboundColumn]


def binding_response(r: Resolved) -> FieldBindingResponse:
    return FieldBindingResponse(
        field=r.field, state=r.state, column=r.column, constant=r.constant,
        values=r.values, problem=r.problem,
    )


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
    bindings: dict[str, tuple[str | None, str | None]],
    fields: Sequence[FieldDef],
) -> dict[str, Resolved]:
    return resolve_bindings(metadata_columns(metadata), bindings, fields)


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
    db: AsyncSession = Depends(get_db),
) -> FieldBindingResponse:
    dataset = (await db.exec(select(Dataset).where(Dataset.slug == slug))).first()
    if dataset is None:
        raise HTTPException(status_code=404, detail="Dataset not found")
    fields = await load_fields(db)
    field = next((f for f in fields if f.key == key), None)
    if field is None:
        raise HTTPException(status_code=404, detail=f"Field not found: {key}")
    dataset_id = dataset.id
    store = await get_active_store(db, dataset_id)
    metadata = await _store_metadata(db, store.id)
    stored = await load_bindings(db, dataset_id)

    new: tuple[str | None, str | None] | None  # None: no row (auto)
    if body.state == "auto":
        new = None
    elif body.state == "none":
        new = (None, None)
    elif body.state == "constant":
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
            raise _invalid(f"{column} is not a categorical column with recorded values")
        labels = {f.key: f.label for f in fields}
        for other_key, (other_column, _) in stored.items():
            if other_key != key and other_column == column:
                raise _invalid(f"{column} already feeds {labels.get(other_key, other_key)}")
        new = (column, None)

    current = stored.get(key)
    if new != current:
        row = (
            await db.exec(
                select(DatasetFieldBinding).where(
                    DatasetFieldBinding.dataset_id == dataset_id,
                    DatasetFieldBinding.field_key == key,
                )
            )
        ).first()
        if new is None:
            await db.delete(row)
        else:
            if row is None:
                row = DatasetFieldBinding(dataset_id=dataset_id, field_key=key)
            row.source_column, row.constant = new
            db.add(row)
        dataset.updated_at = utcnow()
        db.add(dataset)
        await db.commit()
        if metadata is not None:
            await db.refresh(metadata)  # commit expired it
        stored = await load_bindings(db, dataset_id)
    return binding_response(resolve_for_dataset(metadata, stored, fields)[key])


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
    counts: Counter[str] = Counter()
    for dataset, metadata in rows:
        resolved = resolve_for_dataset(metadata, await load_bindings(db, dataset.id), fields)
        used = {r.column for r in resolved.values() if r.column is not None and r.problem is None}
        for name in metadata.obs_facets or {}:
            if name not in used:
                counts[name] += 1
    return UnboundColumnsResponse(
        columns=[UnboundColumn(name=n, dataset_count=c) for n, c in counts.most_common()]
    )
