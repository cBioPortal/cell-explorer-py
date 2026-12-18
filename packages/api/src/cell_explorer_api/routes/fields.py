"""Admin fields: list every field, add custom ones, edit labels and names."""

import re
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from pydantic import Field as SchemaField
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from cell_explorer_api.auth.admin import require_admin
from cell_explorer_api.db import get_db
from cell_explorer_api.db.models import Field, Filter, ReferenceRelease, utcnow
from cell_explorer_api.reference.fields import field_reference
from cell_explorer_api.services.fields import load_fields
from cell_explorer_api.services.value_map.store import has_terms

admin_router = APIRouter(prefix="/admin/fields", tags=["admin"], dependencies=[Depends(require_admin)])

KEY_PATTERN = re.compile(r"^[a-z][a-z0-9_]{0,39}$")
RESERVED_KEYS = {"order", "q", "tab"}
LABEL_MAX = 60


class FieldFilterInfo(BaseModel):
    order: int
    enabled: bool


class FieldAdminResponse(BaseModel):
    key: str
    label: str
    kind: Literal["schema", "custom"]
    canonical: str
    suggested: list[str]
    description: str | None
    filter: FieldFilterInfo | None
    ontologies: list[str]
    release: str | None  # "<ontology> <version>", joined with ", "; None without ontologies
    # Whether values map to terms (also organism ids and is_primary's true/false):
    # such a field's constant is picked as a term.
    has_terms: bool
    placeholders: list[str]


class FieldListAdmin(BaseModel):
    fields: list[FieldAdminResponse]


class FieldCreate(BaseModel):
    key: str
    label: str
    canonical: str
    suggested: list[str] = []
    description: str | None = None


class FieldUpdate(BaseModel):
    label: str | None = None
    canonical: str | None = None
    suggested: list[str] | None = None
    description: str | None = SchemaField(
        default=None,
        description='Omit to keep. Send "" to clear; null is rejected (422).',
    )


def normalise(name: str) -> str:
    """Names match ignoring case, spaces, underscores and hyphens."""
    return re.sub(r"[ _-]", "", name.lower())


def _invalid(detail: str) -> HTTPException:
    return HTTPException(status_code=422, detail=detail)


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


def _clean_description(description: str | None) -> str | None:
    return (description or "").strip() or None


def _check_names(
    key: str, label: str, canonical: str, suggested: list[str], others: list[Field],
    stored: Field | None = None,
) -> None:
    """No name may belong to two fields, whether canonical or suggested, filter or not.

    On an update (`stored` given) only names the edit changes are checked against
    other fields: a changed canonical and newly added suggestions. A collision
    already in the data (the migration can carry one over) must not block every
    other edit of the field.

    Within the field itself a suggested name may not repeat its canonical or
    another suggestion, except names it already stores: the seeded Cell type
    field keeps "celltype", and editing something else must not trip on that.
    """
    kept = {normalise(n) for n in (stored.canonical, *stored.suggested)} if stored else set()
    stored_canonical = normalise(stored.canonical) if stored else None
    stored_suggested = {normalise(n) for n in stored.suggested} if stored else set()
    owner: dict[str, str] = {}
    for other in others:
        if other.key == key:
            continue
        for name in (other.canonical, *other.suggested):
            owner.setdefault(normalise(name), other.label)
    taken = {normalise(canonical): label}
    for i, name in enumerate((canonical, *suggested)):
        norm = normalise(name)
        unchanged = norm == stored_canonical if i == 0 else norm in stored_suggested
        if norm in owner and not unchanged:
            raise _invalid(f"{name} is already used by {owner[norm]}")
        if i > 0 and norm in taken and norm not in kept:
            raise _invalid(f"{name} is already used by {label}")
        taken[norm] = label


async def _all_fields(db: AsyncSession) -> list[Field]:
    return list((await db.exec(select(Field))).all())


async def _ontologies(
    db: AsyncSession, key: str, kind: str, versions: dict[str, str] | None = None,
) -> tuple[list[str], str | None]:
    """A schema field's ontologies and their active release versions, e.g. "CL v2026-03-26"."""
    reference = field_reference(key) if kind == "schema" else None
    if reference is None or not reference.ontologies:
        return [], None
    if versions is None:
        versions = await _active_versions(db)
    names = list(reference.ontologies)
    return names, ", ".join(f"{n} {versions[n]}" for n in names if n in versions) or None


async def _active_versions(db: AsyncSession) -> dict[str, str]:
    rows = (await db.exec(select(ReferenceRelease).where(
        ReferenceRelease.kind == "ontology", ReferenceRelease.active == True,  # noqa: E712
    ))).all()
    return {r.name: r.version for r in rows}


def _term_info(key: str) -> dict:
    reference = field_reference(key)
    return {"has_terms": has_terms(key),
            "placeholders": list(reference.placeholders) if reference else []}


async def _response(db: AsyncSession, field: Field) -> FieldAdminResponse:
    row = await db.get(Filter, field.key)
    ontologies, release = await _ontologies(db, field.key, field.kind)
    return FieldAdminResponse(
        key=field.key, label=field.label, kind=field.kind, canonical=field.canonical,
        suggested=list(field.suggested), description=field.description,
        filter=FieldFilterInfo(order=row.order, enabled=row.enabled) if row else None,
        ontologies=ontologies, release=release, **_term_info(field.key),
    )


@admin_router.get("", response_model=FieldListAdmin)
async def list_fields(db: AsyncSession = Depends(get_db)):
    by_key = {f.key: f for f in await _all_fields(db)}
    versions = await _active_versions(db)
    out = []
    for d in await load_fields(db):
        ontologies, release = await _ontologies(db, d.key, d.kind, versions)
        out.append(FieldAdminResponse(
            key=d.key, label=d.label, kind=d.kind, canonical=d.canonical,
            suggested=list(d.suggested), description=by_key[d.key].description,
            filter=None if d.filter_order is None
            else FieldFilterInfo(order=d.filter_order, enabled=d.filter_enabled),
            ontologies=ontologies, release=release, **_term_info(d.key),
        ))
    return FieldListAdmin(fields=out)


@admin_router.post("", response_model=FieldAdminResponse, status_code=201)
async def create_field(body: FieldCreate, db: AsyncSession = Depends(get_db)):
    if not KEY_PATTERN.match(body.key):
        raise _invalid("invalid key")
    if body.key in RESERVED_KEYS:
        raise _invalid(f"reserved key: {body.key}")
    fields = await _all_fields(db)
    exists = HTTPException(status_code=409, detail=f"key already exists: {body.key}")
    if any(f.key == body.key for f in fields):
        raise exists
    label = _clean_label(body.label)
    canonical, suggested = _clean_names(body.canonical, body.suggested)
    _check_names(body.key, label, canonical, suggested, fields)
    field = Field(
        key=body.key, label=label, kind="custom", canonical=canonical, suggested=suggested,
        description=_clean_description(body.description),
    )
    db.add(field)
    try:
        await db.commit()
    except IntegrityError:
        # Another request added the same key after the check above.
        await db.rollback()
        raise exists
    await db.refresh(field)
    return await _response(db, field)


@admin_router.put("/{key}", response_model=FieldAdminResponse)
async def update_field(key: str, body: FieldUpdate, db: AsyncSession = Depends(get_db)):
    field = await db.get(Field, key)
    if field is None:
        raise HTTPException(status_code=404, detail=f"Field not found: {key}")
    updates = body.model_dump(exclude_unset=True)
    for name, value in updates.items():
        if value is None:
            raise _invalid(f"{name} cannot be null")

    label = _clean_label(updates["label"]) if "label" in updates else field.label
    canonical, suggested = _clean_names(
        updates.get("canonical", field.canonical), updates.get("suggested", list(field.suggested))
    )
    _check_names(key, label, canonical, suggested, await _all_fields(db), stored=field)

    field.label, field.canonical, field.suggested = label, canonical, suggested
    if "description" in updates:
        field.description = _clean_description(updates["description"])
    field.updated_at = utcnow()
    db.add(field)
    await db.commit()
    await db.refresh(field)
    return await _response(db, field)
