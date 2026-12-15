"""Conformance level of one dataset store: explorable, described, harmonised.

A level holds when its own and every lower level's requirements hold. `missing`
lists the items blocking each level (empty where nothing is missing).
"""

from collections.abc import Mapping, Sequence
from typing import Literal

from pydantic import BaseModel
from sqlmodel import col, select
from sqlmodel.ext.asyncio.session import AsyncSession

from cell_explorer_api.db.models import Dataset, DatasetStore, DatasetStoreMetadata
from cell_explorer_api.services.descriptors import effective_descriptors
from cell_explorer_api.services.fields import FieldDef, resolve_for_dataset
from cell_explorer_api.services.store_checks import explorable_problems
from cell_explorer_api.services.value_map.view import build_value_map

CORE_FIELDS = ("cell_type", "tissue", "disease", "assay", "organism")
SCHEMA_VERSION = "1.0.0"

Level = Literal["not_explorable", "explorable", "described", "harmonised"]


class MissingItem(BaseModel):
    text: str
    tab: Literal["fields", "ontology", "overview", "stores"]
    field: str | None = None


class Conformance(BaseModel):
    schema_version: str
    level: Level
    missing: dict[Literal["explorable", "described", "harmonised"], list[MissingItem]]


async def load_active_stores(
    db: AsyncSession, dataset_ids: Sequence,
) -> dict:
    """Active store and its metadata (None when never harvested) per dataset, in one query."""
    if not dataset_ids:
        return {}
    rows = (await db.exec(
        select(DatasetStore, DatasetStoreMetadata)
        .outerjoin(DatasetStoreMetadata, DatasetStoreMetadata.store_id == DatasetStore.id)
        .where(col(DatasetStore.dataset_id).in_(list(dataset_ids)), col(DatasetStore.is_active).is_(True))
    )).all()
    return {store.dataset_id: (store, md) for store, md in rows}


def _values(n: int) -> str:
    return f"{n} value" if n == 1 else f"{n} values"


def _gene_symbols_known(metadata: DatasetStoreMetadata, store: DatasetStore) -> bool:
    d = effective_descriptors(metadata.descriptors, store.descriptor_overrides or {})
    return (
        d["gene_symbol_column"] is not None
        or d["gene_id_type"] == "symbol"
        or "gene_symbol_column" in (store.descriptor_overrides or {})
    )


async def conformance(
    db: AsyncSession, dataset: Dataset, store: DatasetStore,
    metadata: DatasetStoreMetadata | None, fields: Sequence[FieldDef],
    bindings: Mapping[str, tuple[str | None, str | None]],
) -> Conformance:
    labels = {f.key: f.label for f in fields}
    label = lambda key: labels.get(key, key)  # noqa: E731
    resolved = resolve_for_dataset(metadata, bindings, fields)

    explorable = [MissingItem(text=p, tab="stores") for p in explorable_problems(metadata)]

    described: list[MissingItem] = []
    bound: list[str] = []
    for key in CORE_FIELDS:
        r = resolved.get(key)
        if r is not None and r.problem is None and (r.column is not None or r.constant is not None):
            bound.append(key)
        else:
            described.append(MissingItem(text=f"{label(key)}: not bound", tab="fields", field=key))
    if metadata is not None and metadata.descriptors is None:
        described.append(MissingItem(text="Refresh metadata to record descriptors", tab="overview"))
    elif metadata is not None and not _gene_symbols_known(metadata, store):
        described.append(MissingItem(text="Gene symbols unknown", tab="overview"))

    harmonised: list[MissingItem] = []
    if bound:
        facts = (metadata.value_facts if metadata is not None else None) or {}
        vmap = {m.field: m for m in
                (await build_value_map(db, dataset.id, metadata, resolved, fields)).fields}
        for key in bound:
            r, m = resolved[key], vmap.get(key)
            if m is None or (r.constant is None and r.column not in facts):
                harmonised.append(MissingItem(
                    text=f"{label(key)}: refresh metadata to record values",
                    tab="ontology", field=key))
                continue
            unconfirmed = m.counts.suggested + m.counts.unmapped
            deprecated = sum(1 for v in m.values
                             if v.entry and v.entry.status == "confirmed" and v.entry.flag == "deprecated")
            if unconfirmed:
                harmonised.append(MissingItem(
                    text=f"{label(key)}: {_values(unconfirmed)} not confirmed",
                    tab="ontology", field=key))
            if deprecated:
                text = (f"{label(key)}: {_values(deprecated)} "
                        f"{'uses' if deprecated == 1 else 'use'} deprecated terms")
                harmonised.append(MissingItem(text=text, tab="ontology", field=key))

    level: Level = "not_explorable"
    if not explorable:
        level = "explorable"
        if not described:
            level = "described"
            if not harmonised:
                level = "harmonised"
    return Conformance(
        schema_version=SCHEMA_VERSION, level=level,
        missing={"explorable": explorable, "described": described, "harmonised": harmonised},
    )
