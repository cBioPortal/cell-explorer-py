"""Dataset lineage: which datasets a derived dataset was made from."""

import uuid
from collections.abc import Iterable

from fastapi import HTTPException
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import col, select

from cell_explorer_api.db.models import Dataset, DatasetLineage


async def load_lineage(
    db: AsyncSession, dataset_ids: Iterable[uuid.UUID]
) -> dict[uuid.UUID, list[str]]:
    """Parent slugs (sorted) per dataset; datasets without parents are absent."""
    ids = list(dataset_ids)
    if not ids:
        return {}
    rows = (await db.exec(
        select(DatasetLineage.dataset_id, Dataset.slug)
        .join(Dataset, Dataset.id == DatasetLineage.derived_from_dataset_id)
        .where(col(DatasetLineage.dataset_id).in_(ids))
    )).all()
    out: dict[uuid.UUID, list[str]] = {}
    for dataset_id, slug in rows:
        out.setdefault(dataset_id, []).append(slug)
    return {k: sorted(v) for k, v in out.items()}


async def _would_cycle(db: AsyncSession, dataset_id: uuid.UUID, parent_ids: set[uuid.UUID]) -> bool:
    """True when `dataset_id` is an ancestor of any of `parent_ids` (breadth-first)."""
    seen: set[uuid.UUID] = set()
    frontier = set(parent_ids)
    while frontier:
        if dataset_id in frontier:
            return True
        seen |= frontier
        rows = (await db.exec(select(DatasetLineage.derived_from_dataset_id).where(
            col(DatasetLineage.dataset_id).in_(frontier)))).all()
        frontier = set(rows) - seen
    return False


async def set_lineage(
    db: AsyncSession, dataset: Dataset, status: str, parent_slugs: list[str] | None
) -> None:
    """Set the dataset's status and parents; `parent_slugs=None` keeps the current parents.

    `primary` clears the parents. Raises HTTPException(422) for parents on a
    primary dataset, unknown parents, self-links and cycles.
    """
    if status == "primary":
        if parent_slugs:
            raise HTTPException(
                status_code=422, detail="derived_from needs primary_status 'derived'")
        parent_slugs = []
    dataset.primary_status = status
    if parent_slugs is None:
        return
    slugs = set(parent_slugs)
    if dataset.slug in slugs:
        raise HTTPException(status_code=422, detail="A dataset cannot be derived from itself")
    parents = (await db.exec(select(Dataset).where(col(Dataset.slug).in_(slugs)))).all() if slugs else []
    unknown = slugs - {p.slug for p in parents}
    if unknown:
        raise HTTPException(
            status_code=422, detail=f"Unknown parent dataset: {', '.join(sorted(unknown))}")
    parent_ids = {p.id for p in parents}
    if await _would_cycle(db, dataset.id, parent_ids):
        raise HTTPException(status_code=422, detail="Parents would create a cycle")
    await db.exec(delete(DatasetLineage).where(DatasetLineage.dataset_id == dataset.id))
    for pid in parent_ids:
        db.add(DatasetLineage(dataset_id=dataset.id, derived_from_dataset_id=pid))
