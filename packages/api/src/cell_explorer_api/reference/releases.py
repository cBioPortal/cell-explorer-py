"""Pinned reference files vendored under ``reference/data``."""

from dataclasses import dataclass
from typing import Literal


@dataclass(frozen=True)
class ReferenceFile:
    kind: Literal["ontology", "genes"]
    name: str
    organism: str | None
    version: str
    filename: str
    sha256: str


REFERENCES: tuple[ReferenceFile, ...] = (
    ReferenceFile(
        "ontology",
        "CL",
        None,
        "v2026-03-26",
        "CL-ontology-v2026-03-26.json.zst",
        "ee9b84956ca31195a65f63b6e67e993d58fd3f5fb577a61536dfd122fba06dde",
    ),
    ReferenceFile(
        "ontology",
        "UBERON",
        None,
        "v2026-04-01",
        "UBERON-ontology-v2026-04-01.json.zst",
        "fef8c625f19c734ef7eda66d16c48b295d47ed7bea384dd4d0b4babd81bc8961",
    ),
    ReferenceFile(
        "ontology",
        "MONDO",
        None,
        "v2026-05-05",
        "MONDO-ontology-v2026-05-05.json.zst",
        "5df6f6131a69ce93581b9dc57bee51919fb9b025d8bca71b3ed08e8b2f3a2dd5",
    ),
    ReferenceFile(
        "ontology",
        "EFO",
        None,
        "v3.90.0",
        "EFO-ontology-v3.90.0.json.zst",
        "b8c62abf28956b5fb703abc0a26784620518d078a1b1a6620541b5f67057fe02",
    ),
    ReferenceFile(
        "ontology",
        "PATO",
        None,
        "v2025-05-14",
        "PATO-ontology-v2025-05-14.json.zst",
        "551f7ec81a6f8e328ee8d5efbf1d24db7a85edd872b4bcd029c64755a61a85b1",
    ),
    ReferenceFile(
        "ontology",
        "HsapDv",
        None,
        "v2025-01-23",
        "HsapDv-ontology-v2025-01-23.json.zst",
        "b087ce09f422c54dd56096f332a181b72b71a4c6ec035a5c2322fcebdff15ca1",
    ),
    ReferenceFile(
        "ontology",
        "MmusDv",
        None,
        "v2025-01-23",
        "MmusDv-ontology-v2025-01-23.json.zst",
        "f11ecf0c4f3bf94c555c8aae11b8c37469cc76b3c458bf623015fed94d00d060",
    ),
    ReferenceFile(
        "ontology",
        "OncoTree",
        None,
        "oncotree_2026_11_20",
        "oncotree_2026_11_20.json.gz",
        "f32324c491d20970198549bc350e83d691efd6a5a766eb7764ee429f237029ba",
    ),
    ReferenceFile(
        "genes",
        "GENCODE",
        "human",
        "v44",
        "genes_homo_sapiens.csv.gz",
        "457eb4fb9b9976a89acb45ad8a574b68dae694451ef1b7c111c664d707a807c1",
    ),
    ReferenceFile(
        "genes",
        "GENCODE",
        "mouse",
        "vM33",
        "genes_mus_musculus.csv.gz",
        "b4b4590733eafbb6183fb859f154e6a6a5e0d553f655b1647d2359cef14f41aa",
    ),
)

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
