"""Admin reference data: term search (one field or every field) and the loaded releases."""

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from cell_explorer_api.auth.admin import require_admin
from cell_explorer_api.db import get_db
from cell_explorer_api.db.models import ReferenceRelease
from cell_explorer_api.reference.fields import FIELD_REFERENCES, field_reference
from cell_explorer_api.reference.lookup import search_ontology, term_detail
from cell_explorer_api.reference.releases import ONTOLOGY_NAMES
from cell_explorer_api.reference.search import search_any_terms, search_terms

router = APIRouter(
    prefix="/admin", tags=["admin"], dependencies=[Depends(require_admin)]
)


class TermResult(BaseModel):
    term_id: str
    label: str
    ontology: str
    matched: str | None
    deprecated: bool = False
    fields: list[str] | None = None  # ontology lookups only


class TermRefResponse(BaseModel):
    term_id: str
    label: str


class TermDetailResponse(BaseModel):
    term_id: str
    label: str
    ontology: str
    description: str | None
    synonyms: list[str]
    deprecated: bool
    replaced_by: str | None
    parents: list[TermRefResponse]
    fields: list[str]
    term_url: str | None


class TermSearchResponse(BaseModel):
    field: str | None  # None: every field's terms
    results: list[TermResult]


class ReleaseResponse(BaseModel):
    kind: str
    name: str
    organism: str | None
    version: str
    active: bool


class FieldReferenceResponse(BaseModel):
    field: str
    ontologies: list[str]
    root: str | None
    only: list[str]
    extra: list[str]
    placeholders: list[str]


class ReferenceResponse(BaseModel):
    releases: list[ReleaseResponse]
    fields: list[FieldReferenceResponse]


@router.get(
    "/terms", response_model=TermSearchResponse, response_model_exclude_unset=True
)
def search_field_terms(
    q: str,
    field: str | None = None,
    ontology: str | None = None,
    limit: int = Query(20, ge=1, le=50),
) -> TermSearchResponse:
    if field is not None and ontology is not None:
        raise HTTPException(
            status_code=422, detail="Use either field or ontology, not both"
        )
    if ontology is not None and ontology not in ONTOLOGY_NAMES:
        raise HTTPException(status_code=404, detail=f"Unknown ontology '{ontology}'")
    if field is not None and field_reference(field) is None:
        raise HTTPException(status_code=404, detail=f"Field '{field}' has no ontology")
    if len(q.strip()) < 2:
        raise HTTPException(
            status_code=422, detail="Query must be at least 2 characters"
        )
    if ontology is not None:
        return TermSearchResponse(
            field=None,
            results=[
                TermResult(
                    term_id=h.term_id,
                    label=h.label,
                    ontology=ontology,
                    matched=h.matched,
                    deprecated=h.deprecated,
                    fields=list(h.fields),
                )
                for h in search_ontology(ontology, q, limit)
            ],
        )
    hits = (
        search_terms(field, q, limit)
        if field is not None
        else search_any_terms(q, limit)
    )
    return TermSearchResponse(
        field=field,
        results=[
            TermResult(
                term_id=h.term_id, label=h.label, ontology=h.ontology, matched=h.matched
            )
            for h in hits
        ],
    )


@router.get("/terms/{term_id}", response_model=TermDetailResponse)
def get_term(term_id: str) -> TermDetailResponse:
    d = term_detail(term_id)
    if d is None:
        raise HTTPException(status_code=404, detail=f"Unknown term '{term_id}'")
    return TermDetailResponse(
        term_id=d.term_id,
        label=d.label,
        ontology=d.ontology,
        description=d.description,
        synonyms=d.synonyms,
        deprecated=d.deprecated,
        replaced_by=d.replaced_by,
        parents=[TermRefResponse(term_id=p.term_id, label=p.label) for p in d.parents],
        fields=d.fields,
        term_url=d.term_url,
    )


@router.get("/reference", response_model=ReferenceResponse)
async def get_reference(db: AsyncSession = Depends(get_db)) -> ReferenceResponse:
    rows = (
        await db.exec(
            select(ReferenceRelease).order_by(
                ReferenceRelease.kind,
                ReferenceRelease.name,
                ReferenceRelease.organism.asc().nulls_first(),
            )
        )
    ).all()
    return ReferenceResponse(
        releases=[
            ReleaseResponse(
                kind=r.kind,
                name=r.name,
                organism=r.organism,
                version=r.version,
                active=r.active,
            )
            for r in rows
        ],
        fields=[
            FieldReferenceResponse(
                field=f.field,
                ontologies=list(f.ontologies),
                root=f.root,
                only=list(f.only),
                extra=list(f.extra),
                placeholders=list(f.placeholders),
            )
            for f in FIELD_REFERENCES.values()
        ],
    )
