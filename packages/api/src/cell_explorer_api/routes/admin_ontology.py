"""Admin ontology views across datasets: term search and mapping coverage."""

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlmodel.ext.asyncio.session import AsyncSession

from cell_explorer_api.auth.admin import require_admin
from cell_explorer_api.db import get_db
from cell_explorer_api.services.coverage import CoverageResponse, coverage
from cell_explorer_api.services.term_search import TermSearchResult, search_datasets

MAX_TERMS = 5

router = APIRouter(prefix="/admin", tags=["admin"], dependencies=[Depends(require_admin)])


@router.get("/term-search", response_model=TermSearchResult)
async def term_search(
    term: list[str] = Query(default=[]),
    include_suggested: bool = False,
    db: AsyncSession = Depends(get_db),
) -> TermSearchResult:
    if not 1 <= len(term) <= MAX_TERMS:
        raise HTTPException(status_code=422, detail=f"Give 1 to {MAX_TERMS} terms")
    return await search_datasets(db, term, include_suggested)


@router.get("/coverage", response_model=CoverageResponse)
async def mapping_coverage(db: AsyncSession = Depends(get_db)) -> CoverageResponse:
    return await coverage(db)
