"""Priority filters: the public list and the admin settings."""

import re

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from cell_explorer_api.auth.admin import require_admin
from cell_explorer_api.db import get_db
from cell_explorer_api.db.models import Filter, utcnow
from cell_explorer_api.services.facets import load_filters

router = APIRouter(prefix="/filters", tags=["filters"])
admin_router = APIRouter(prefix="/admin/filters", tags=["admin"], dependencies=[Depends(require_admin)])

KEY_PATTERN = re.compile(r"^[a-z][a-z0-9_]{0,39}$")
RESERVED_KEYS = {"order", "q", "tab"}
LABEL_MAX = 60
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
    canonical: str
    suggested: list[str]
    enabled: bool


class FilterListAdmin(BaseModel):
    filters: list[FilterAdminResponse]


class FilterCreate(BaseModel):
    key: str
    label: str
    canonical: str
    suggested: list[str] = []


class FilterUpdate(BaseModel):
    label: str | None = None
    canonical: str | None = None
    suggested: list[str] | None = None
    enabled: bool | None = None


class FilterOrder(BaseModel):
    keys: list[str]


def normalise(name: str) -> str:
    """Names match ignoring case, spaces, underscores and hyphens."""
    return re.sub(r"[ _-]", "", name.lower())


def _invalid(detail: str) -> HTTPException:
    return HTTPException(status_code=422, detail=detail)


def _to_admin(row: Filter) -> FilterAdminResponse:
    return FilterAdminResponse(
        key=row.key, label=row.label, order=row.order, canonical=row.canonical,
        suggested=list(row.suggested), enabled=row.enabled,
    )


async def _all(db: AsyncSession) -> list[Filter]:
    return list((await db.exec(select(Filter).order_by(Filter.order, Filter.key))).all())


def _clean_label(label: str) -> str:
    label = label.strip()
    if not label:
        raise _invalid("label is required")
    if len(label) > LABEL_MAX:
        raise _invalid(f"label must be at most {LABEL_MAX} characters")
    return label


def _clean_names(canonical: str, suggested: list[str]) -> tuple[str, list[str]]:
    canonical = canonical.strip()
    if not canonical:
        raise _invalid("canonical is required")
    return canonical, [s.strip() for s in suggested if s.strip()]


def _check_names(
    key: str, label: str, canonical: str, suggested: list[str], others: list[Filter],
    stored: Filter | None = None,
) -> None:
    """No name may belong to two filters, whether canonical or suggested, on or off.

    Within the filter itself a suggested name may not repeat its canonical or
    another suggestion, except names it already stores: the seeded Cell type
    filter keeps "celltype", and editing something else must not trip on that.
    """
    kept = {normalise(n) for n in (stored.canonical, *stored.suggested)} if stored else set()
    owner: dict[str, str] = {}
    for other in others:
        if other.key == key:
            continue
        for name in (other.canonical, *other.suggested):
            owner.setdefault(normalise(name), other.label)
    taken = {normalise(canonical): label}
    for i, name in enumerate((canonical, *suggested)):
        norm = normalise(name)
        if norm in owner:
            raise _invalid(f"{name} is already used by {owner[norm]}")
        if i > 0 and norm in taken and norm not in kept:
            raise _invalid(f"{name} is already used by {label}")
        taken[norm] = label


@router.get("", response_model=FilterListPublic)
async def list_public_filters(db: AsyncSession = Depends(get_db)):
    definitions = await load_filters(db, enabled_only=True)
    return FilterListPublic(
        filters=[FilterPublic(key=d.key, label=d.label, order=d.order) for d in definitions]
    )


@admin_router.get("", response_model=FilterListAdmin)
async def list_filters(db: AsyncSession = Depends(get_db)):
    return FilterListAdmin(filters=[_to_admin(r) for r in await _all(db)])


@admin_router.post("", response_model=FilterAdminResponse, status_code=201)
async def add_filter(body: FilterCreate, db: AsyncSession = Depends(get_db)):
    if not KEY_PATTERN.match(body.key):
        raise _invalid("invalid key")
    if body.key in RESERVED_KEYS:
        raise _invalid(f"reserved key: {body.key}")
    rows = await _all(db)
    if any(r.key == body.key for r in rows):
        raise _invalid(f"key already exists: {body.key}")
    label = _clean_label(body.label)
    canonical, suggested = _clean_names(body.canonical, body.suggested)
    _check_names(body.key, label, canonical, suggested, rows)
    row = Filter(
        key=body.key, label=label, canonical=canonical, suggested=suggested,
        order=max((r.order for r in rows), default=0) + ORDER_STEP, enabled=True,
    )
    db.add(row)
    try:
        await db.commit()
    except IntegrityError:
        # Another request added the same key after the check above.
        await db.rollback()
        raise _invalid(f"key already exists: {body.key}")
    await db.refresh(row)
    return _to_admin(row)


# Declared before /{key} so "order" is not read as a key.
@admin_router.put("/order", response_model=FilterListAdmin)
async def reorder_filters(body: FilterOrder, db: AsyncSession = Depends(get_db)):
    rows = await _all(db)
    if len(body.keys) != len(set(body.keys)) or set(body.keys) != {r.key for r in rows}:
        raise _invalid("order must list every filter exactly once")
    by_key = {r.key: r for r in rows}
    for i, key in enumerate(body.keys, start=1):
        row = by_key[key]
        row.order = i * ORDER_STEP
        row.updated_at = utcnow()
        db.add(row)
    await db.commit()
    return FilterListAdmin(filters=[_to_admin(r) for r in await _all(db)])


@admin_router.put("/{key}", response_model=FilterAdminResponse)
async def update_filter(key: str, body: FilterUpdate, db: AsyncSession = Depends(get_db)):
    rows = await _all(db)
    row = next((r for r in rows if r.key == key), None)
    if row is None:
        raise HTTPException(status_code=404, detail=f"Filter not found: {key}")
    updates = body.model_dump(exclude_unset=True)
    for field, value in updates.items():
        if value is None:
            raise _invalid(f"{field} cannot be null")

    label = _clean_label(updates["label"]) if "label" in updates else row.label
    canonical, suggested = _clean_names(
        updates.get("canonical", row.canonical), updates.get("suggested", list(row.suggested))
    )
    enabled = updates.get("enabled", row.enabled)
    if not enabled and not any(r.enabled for r in rows if r.key != key):
        raise _invalid("at least one filter must stay on")
    _check_names(key, label, canonical, suggested, rows, stored=row)

    row.label, row.canonical, row.suggested, row.enabled = label, canonical, suggested, enabled
    row.updated_at = utcnow()
    db.add(row)
    await db.commit()
    await db.refresh(row)
    return _to_admin(row)
