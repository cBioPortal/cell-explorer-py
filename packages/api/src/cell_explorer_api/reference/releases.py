"""Pinned reference files vendored under ``reference/data``.

Pins and provenance live in ``data/sources.json`` so the app and the build
script read the same values.
"""

import json
from dataclasses import dataclass
from importlib import resources
from typing import Literal


@dataclass(frozen=True)
class ReferenceFile:
    kind: Literal["ontology", "genes"]
    name: str
    organism: str | None
    version: str
    filename: str
    sha256: str
    full_name: str
    publisher: str
    licence: str | None
    licence_url: str | None
    download_url: str
    download_sha256: str | None
    term_url: str | None  # pattern with {id} / {local} placeholders
    term_count: int | None
    built: str | None  # ISO date of the last build


def _load() -> tuple[ReferenceFile, ...]:
    raw = (resources.files("cell_explorer_api.reference") / "data" / "sources.json").read_text()
    return tuple(ReferenceFile(**entry) for entry in json.loads(raw))


REFERENCES: tuple[ReferenceFile, ...] = _load()

ONTOLOGY_NAMES: tuple[str, ...] = (
    "CL",
    "UBERON",
    "MONDO",
    "EFO",
    "PATO",
    "HsapDv",
    "MmusDv",
    "OncoTree",
)


def reference_file(
    kind: str, name: str, organism: str | None = None
    ) -> ReferenceFile:
    for ref in REFERENCES:
        if (ref.kind, ref.name, ref.organism) == (kind, name, organism):
            return ref
    raise KeyError((kind, name, organism))
