"""Term search over the vendored ontologies, restricted to each field's allowed terms.

Only trimmed entries are cached per field; the parsed ontologies are dropped after the build.
"""

from dataclasses import dataclass
from functools import cache

from cell_explorer_api.reference.fields import ORGANISM_LABELS, field_reference
from cell_explorer_api.reference.files import read_ontology


@dataclass(frozen=True)
class SearchEntry:
    term_id: str
    label: str
    synonyms: tuple[str, ...]
    ontology: str


@dataclass(frozen=True)
class SearchHit:
    term_id: str
    label: str
    synonyms: tuple[str, ...]
    ontology: str
    matched: str | None


def _norm(text: str) -> str:
    return " ".join(text.casefold().split())


@cache
def field_index(field: str) -> tuple[SearchEntry, ...]:
    """Allowed, non-deprecated terms of a field; empty for fields without an ontology."""
    ref = field_reference(field)
    if ref is None:
        return ()
    if not ref.ontologies:
        return tuple(
            SearchEntry(tid, label, (), "NCBITaxon")
            for tid, label in ORGANISM_LABELS.items()
            if not ref.only or tid in ref.only
        )
    entries: list[SearchEntry] = []
    for name in ref.ontologies:
        terms = read_ontology(name)
        for t in terms.values():
            if t.deprecated:
                continue
            if ref.only:
                ok = t.term_id in ref.only
            elif ref.root is None:
                ok = True
            else:
                ok = (ref.root in terms and ref.root in t.ancestors) or t.term_id in ref.extra
            if ok:
                entries.append(SearchEntry(t.term_id, t.label, tuple(t.synonyms), name))
        del terms
    return tuple(entries)


def allowed_term(field: str, term_id: str) -> SearchEntry | None:
    return _by_id(field).get(term_id)


@cache
def _by_id(field: str) -> dict[str, SearchEntry]:
    return {e.term_id: e for e in field_index(field)}


def _rank(entry: SearchEntry, q: str) -> tuple[int, str | None] | None:
    if _norm(entry.term_id) == q:
        return 0, None
    label = _norm(entry.label)
    if label == q:
        return 1, None
    syns = [(s, _norm(s)) for s in entry.synonyms]
    for raw, s in syns:
        if s == q:
            return 2, raw
    if label.startswith(q):
        return 3, None
    for raw, s in syns:
        if s.startswith(q):
            return 4, raw
    if q in label:
        return 5, None
    for raw, s in syns:
        if q in s:
            return 6, raw
    return None


def search_terms(field: str, q: str, limit: int = 20) -> list[SearchHit]:
    nq = _norm(q)
    if not nq:
        return []
    scored = []
    for entry in field_index(field):
        r = _rank(entry, nq)
        if r is not None:
            scored.append((r[0], len(entry.label), entry.term_id, r[1], entry))
    scored.sort(key=lambda s: s[:3])
    return [
        SearchHit(e.term_id, e.label, e.synonyms, e.ontology, matched)
        for _, _, _, matched, e in scored[:limit]
    ]
