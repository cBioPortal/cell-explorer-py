"""Priority filters: the public list and the admin settings."""

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from cell_explorer_api.auth.admin import require_admin
from cell_explorer_api.db import get_db
from cell_explorer_api.db.models import Field, Filter, utcnow
from cell_explorer_api.services.facets import load_filters

router = APIRouter(prefix="/filters", tags=["filters"])
admin_router = APIRouter(prefix="/admin/filters", tags=["admin"], dependencies=[Depends(require_admin)])

ORDER_STEP = 10


class FilterPublic(BaseModel):
    key: str
    label: str
    order: int


class FilterListPublic(BaseModel):
    filters: list[FilterPublic]


class FilterAdminResponse(BaseModel):
    key: str
    label: str
    order: int
    enabled: bool


class FilterListAdmin(BaseModel):
    filters: list[FilterAdminResponse]


class FilterAdd(BaseModel):
    field: str


class FilterUpdate(BaseModel):
    enabled: bool


class FilterOrder(BaseModel):
    keys: list[str]


def _invalid(detail: str) -> HTTPException:
    return HTTPException(status_code=422, detail=detail)


def _to_admin(row: Filter, field: Field) -> FilterAdminResponse:
    return FilterAdminResponse(key=row.key, label=field.label, order=row.order, enabled=row.enabled)


async def _all(db: AsyncSession) -> list[tuple[Filter, Field]]:
    """Every filter with its field, in order."""
    stmt = (
        select(Filter, Field).join(Field, Field.key == Filter.key)
        .order_by(Filter.order, Filter.key)
    )
    return [(f, fld) for f, fld in (await db.exec(stmt)).all()]


@router.get("", response_model=FilterListPublic)
async def list_public_filters(db: AsyncSession = Depends(get_db)):
    definitions = await load_filters(db, enabled_only=True)
    return FilterListPublic(
        filters=[FilterPublic(key=d.key, label=d.label, order=d.order) for d in definitions]
    )


@admin_router.get("", response_model=FilterListAdmin)
async def list_filters(db: AsyncSession = Depends(get_db)):
    return FilterListAdmin(filters=[_to_admin(f, fld) for f, fld in await _all(db)])


@admin_router.post("", response_model=FilterAdminResponse, status_code=201)
async def add_filter(body: FilterAdd, db: AsyncSession = Depends(get_db)):
    field = await db.get(Field, body.field)
    if field is None:
        raise HTTPException(status_code=404, detail=f"Field not found: {body.field}")
    rows = await _all(db)
    taken = HTTPException(status_code=409, detail=f"already a filter: {body.field}")
    if any(f.key == body.field for f, _ in rows):
        raise taken
    row = Filter(
        key=body.field, order=max((f.order for f, _ in rows), default=0) + ORDER_STEP, enabled=True,
    )
    db.add(row)
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise taken
    await db.refresh(row)
    await db.refresh(field)
    return _to_admin(row, field)


# Declared before /{key} so "order" is not read as a key.
@admin_router.put("/order", response_model=FilterListAdmin)
async def reorder_filters(body: FilterOrder, db: AsyncSession = Depends(get_db)):
    rows = await _all(db)
    if len(body.keys) != len(set(body.keys)) or set(body.keys) != {f.key for f, _ in rows}:
        raise _invalid("order must list every filter exactly once")
    by_key = {f.key: f for f, _ in rows}
    for i, key in enumerate(body.keys, start=1):
        row = by_key[key]
        row.order = i * ORDER_STEP
        row.updated_at = utcnow()
        db.add(row)
    await db.commit()
    return FilterListAdmin(filters=[_to_admin(f, fld) for f, fld in await _all(db)])


@admin_router.put("/{key}", response_model=FilterAdminResponse)
async def update_filter(key: str, body: FilterUpdate, db: AsyncSession = Depends(get_db)):
    rows = await _all(db)
    found = next(((f, fld) for f, fld in rows if f.key == key), None)
    if found is None:
        raise HTTPException(status_code=404, detail=f"Filter not found: {key}")
    row, field = found
    if not body.enabled and not any(f.enabled for f, _ in rows if f.key != key):
        raise _invalid("at least one filter must stay on")
    row.enabled = body.enabled
    row.updated_at = utcnow()
    db.add(row)
    await db.commit()
    await db.refresh(row)
    await db.refresh(field)
    return _to_admin(row, field)
