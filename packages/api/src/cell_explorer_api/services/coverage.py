"""Mapping coverage across datasets: per dataset and field, how many values are confirmed.

Datasets without an active store are listed as not explorable with every field unbound.
"""

from datetime import datetime

from pydantic import BaseModel
from sqlalchemy import func
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from cell_explorer_api.db.models import Collection, Dataset, DatasetValueMap
from cell_explorer_api.services.conformance import CORE_FIELDS, conformance, load_active_stores
from cell_explorer_api.services.fields import FieldDef, load_all_bindings, load_fields, resolve_for_dataset
from cell_explorer_api.services.lineage import load_lineage
from cell_explorer_api.services.value_map.view import build_value_map, recorded_values


class FieldCoverage(BaseModel):
    field: str
    label: str
    bound: bool
    total: int | None  # recorded values; None when unbound or not recorded
    mapped: int
    suggested: int
    unmapped: int
    flagged: int
    orphaned: int


class CoverageRow(BaseModel):
    slug: str
    name: str
    collection: str | None  # collection name
    primary_status: str
    derived_from: list[str]
    level: str
    fields: list[FieldCoverage]  # core fields first, then other bound schema fields
    unconfirmed: int  # suggested + unmapped over bound fields with recorded values
    last_change: datetime | None  # latest value map update


class CoverageResponse(BaseModel):
    datasets: list[CoverageRow]


def _unbound(f: FieldDef) -> FieldCoverage:
    return FieldCoverage(field=f.key, label=f.label, bound=False, total=None,
                         mapped=0, suggested=0, unmapped=0, flagged=0, orphaned=0)


async def coverage(db: AsyncSession) -> CoverageResponse:
    datasets = (await db.exec(
        select(Dataset, Collection.name).outerjoin(Collection, Collection.id == Dataset.collection_id)
    )).all()
    ids = [d.id for d, _ in datasets]
    stores = await load_active_stores(db, ids)
    fields = await load_fields(db)
    bindings = await load_all_bindings(db, ids)
    lineage = await load_lineage(db, ids)
    changed = dict((await db.exec(
        select(DatasetValueMap.dataset_id, func.max(DatasetValueMap.updated_at))
        .group_by(DatasetValueMap.dataset_id))).all())
    schema = {f.key: f for f in fields if f.kind == "schema"}

    rows = []
    for dataset, collection in datasets:
        store, md = stores.get(dataset.id, (None, None))
        covs: dict[str, FieldCoverage] = {}
        if store is None:
            level = "not_explorable"
        else:
            level = (await conformance(db, dataset, store, md, fields, bindings[dataset.id])).level
            resolved = resolve_for_dataset(md, bindings[dataset.id], fields)
            facts = (md.value_facts if md is not None else None) or {}
            for m in (await build_value_map(db, dataset.id, md, resolved, fields)).fields:
                f = schema[m.field]
                recorded = recorded_values(resolved[m.field], facts) is not None
                covs[m.field] = FieldCoverage(
                    field=m.field, label=f.label, bound=True,
                    total=len(m.values) if recorded else None,
                    mapped=m.counts.mapped, suggested=m.counts.suggested,
                    unmapped=m.counts.unmapped, flagged=m.counts.flagged,
                    orphaned=len(m.orphaned))
        listed = [covs.get(k) or _unbound(schema[k]) for k in CORE_FIELDS if k in schema]
        listed += [c for k, c in covs.items() if k not in CORE_FIELDS]
        # build_value_map yields fields in load_fields order, so covs already is.
        unconfirmed = sum(c.suggested + c.unmapped for c in listed if c.total is not None)
        rows.append(CoverageRow(
            slug=dataset.slug, name=dataset.name, collection=collection,
            primary_status=dataset.primary_status, derived_from=lineage.get(dataset.id, []),
            level=level, fields=listed, unconfirmed=unconfirmed, last_change=changed.get(dataset.id),
        ))
    rows.sort(key=lambda r: (-r.unconfirmed, r.name.casefold(), r.slug))
    return CoverageResponse(datasets=rows)
