"""Pure readers for the vendored reference files."""

import csv
import gzip
import io
import json
from dataclasses import dataclass
from functools import cache
from importlib import resources
from typing import Literal

import zstandard

from cell_explorer_api.reference.releases import reference_file


@dataclass(frozen=True)
class RawTerm:
    term_id: str
    label: str
    synonyms: tuple[str, ...]
    deprecated: bool
    replaced_by: str | None
    ancestors: tuple[str, ...]  # nearest first
    description: str | None = None
    parents: tuple[str, ...] = ()  # distance-1 ancestors


def files_root():
    return resources.files("cell_explorer_api.reference") / "data"


def _read_oncotree(raw: bytes) -> dict[str, RawTerm]:
    nodes = {n["code"]: n for n in json.loads(gzip.decompress(raw))}
    terms: dict[str, RawTerm] = {}
    for code, node in nodes.items():
        ancestors: list[str] = []
        parent = node.get("parent")
        while parent and parent != "TISSUE" and parent in nodes:
            ancestors.append(parent)
            parent = nodes[parent].get("parent")
        p = node.get("parent")
        parents = (p,) if p and p != "TISSUE" and p in nodes else ()
        terms[code] = RawTerm(
            code, node["name"], (), False, None, tuple(ancestors), None, parents
        )
    return terms


def read_ontology(name: str) -> dict[str, RawTerm]:
    """Read an ontology fresh from disk; callers cache what they keep."""
    raw = (files_root() / reference_file("ontology", name).filename).read_bytes()
    if name == "OncoTree":
        return _read_oncotree(raw)
    data = json.loads(
        zstandard.ZstdDecompressor().stream_reader(io.BytesIO(raw)).read()
    )
    terms: dict[str, RawTerm] = {}
    for term_id, entry in data.items():
        ancestors = sorted(
            entry.get("ancestors", {}).items(), key=lambda kv: (kv[1], kv[0])
        )
        terms[term_id] = RawTerm(
            term_id=term_id,
            label=entry.get("label", ""),
            synonyms=tuple(entry.get("synonyms") or ()),
            deprecated=bool(entry.get("deprecated")),
            replaced_by=entry.get("replaced_by") or None,
            ancestors=tuple(a for a, _ in ancestors),
            description=entry.get("description") or None,
            parents=tuple(sorted(a for a, d in ancestors if d == 1)),
        )
    return terms


@cache
def read_gene_ids(organism: Literal["human", "mouse"]) -> frozenset[str]:
    raw = (
        files_root() / reference_file("genes", "GENCODE", organism).filename
    ).read_bytes()
    text = gzip.decompress(raw).decode()
    return frozenset(
        row[0].split(".")[0] for row in csv.reader(io.StringIO(text)) if row
    )
