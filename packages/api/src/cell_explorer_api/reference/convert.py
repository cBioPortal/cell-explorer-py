"""Pure converters from publisher releases to the vendored file formats."""

import re
from collections import defaultdict, deque
from collections.abc import Iterable

PART_OF = "BFO_0000050"
REPLACED_BY = "IAO_0100001"
_LOCAL = re.compile(r"^[A-Za-z][A-Za-z0-9]*_[^/#]+$")
_GTF_ATTR = re.compile(r'(\w+) "([^"]*)"')


def _curie(uri: str) -> str:
    """``http://purl.obolibrary.org/obo/CL_0000583`` -> ``CL:0000583``."""
    if "/" in uri:
        local = uri.rsplit("/", 1)[1]
        if _LOCAL.match(local):
            return local.replace("_", ":", 1)
    return uri


def convert_obo_graph(graph: dict, prefix: str) -> dict[str, dict]:
    """Per-term dict for one ontology from an OBO graph JSON ``graphs[0]``.

    Ancestors follow ``is_a`` and ``part_of`` by shortest distance and keep
    only ``prefix`` ids; synonyms are exact only.
    """
    own = prefix + ":"
    terms: dict[str, dict] = {}
    for node in graph["nodes"]:
        if node.get("type") != "CLASS":
            continue
        term_id = _curie(node["id"])
        if not term_id.startswith(own):
            continue
        meta = node.get("meta") or {}
        replaced = [
            _curie(p["val"])
            for p in meta.get("basicPropertyValues", [])
            if p["pred"].endswith(REPLACED_BY)
        ]
        term = {
            "label": node.get("lbl", ""),
            "synonyms": sorted(
                {
                    s["val"]
                    for s in meta.get("synonyms", [])
                    if s.get("pred") == "hasExactSynonym"
                }
            ),
            "deprecated": bool(meta.get("deprecated")),
            "description": (meta.get("definition") or {}).get("val", ""),
            "ancestors": {},
        }
        if replaced:
            term["replaced_by"] = replaced[0]
        terms[term_id] = term

    parents: dict[str, set[str]] = defaultdict(set)
    for edge in graph["edges"]:
        pred = edge["pred"]
        if pred == "is_a" or pred.endswith(PART_OF):
            parents[_curie(edge["sub"])].add(_curie(edge["obj"]))

    for term_id, term in terms.items():
        seen = {term_id}
        queue = deque([(term_id, 0)])
        while queue:
            current, dist = queue.popleft()
            for parent in parents.get(current, ()):
                if parent not in seen:
                    seen.add(parent)
                    queue.append((parent, dist + 1))
                    if parent.startswith(own):
                        term["ancestors"][parent] = dist + 1
    return terms


def normalise_oncotree(nodes: list[dict]) -> list[dict]:
    """OncoTree returns nodes in a different order per call; sort by code."""
    return sorted(nodes, key=lambda n: n["code"])


def gene_rows_from_gtf(lines: Iterable[str]) -> list[tuple[str, str, str]]:
    """(unversioned gene_id, gene_name, gene_type) for ``gene`` features, sorted by id."""
    rows = []
    for line in lines:
        if line.startswith("#"):
            continue
        cols = line.rstrip("\n").split("\t")
        if len(cols) < 9 or cols[2] != "gene":
            continue
        attrs = dict(_GTF_ATTR.findall(cols[8]))
        if "gene_id" not in attrs:
            raise ValueError(f"GTF gene line has no gene_id: {line.rstrip()!r}")
        rows.append(
            (
                attrs["gene_id"].split(".")[0],
                attrs.get("gene_name", ""),
                attrs.get("gene_type", ""),
            )
        )
    return sorted(rows)
