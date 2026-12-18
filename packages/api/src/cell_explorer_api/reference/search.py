"""Term search over the vendored ontologies, restricted to each field's allowed terms.

Only trimmed entries are cached per field; the parsed ontologies are dropped after the build.
"""

from dataclasses import dataclass
from functools import cache
from threading import Lock

from cell_explorer_api.reference.fields import (
    FIELD_REFERENCES,
    ORGANISM_LABELS,
    ORGANISM_SYNONYMS,
    field_reference,
)
from cell_explorer_api.reference.files import read_ontology
from cell_explorer_api.reference.matching import normalise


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


@dataclass(frozen=True)
class _Prepared:
    entry: SearchEntry
    nid: str
    nlabel: str
    nsyns: tuple[tuple[str, str], ...]  # (raw, normalised)
    tlabel: str  # tolerant normalisation (matching.normalise)
    tsyns: tuple[tuple[str, str], ...]  # (raw, tolerant)


_BUILD_LOCK = Lock()


def field_index(field: str) -> tuple[SearchEntry, ...]:
    with _BUILD_LOCK:
        return _field_index(field)


@cache
def _field_index(field: str) -> tuple[SearchEntry, ...]:
    """Allowed, non-deprecated terms of a field; empty for fields without an ontology."""
    ref = field_reference(field)
    if ref is None:
        return ()
    if not ref.ontologies:
        return tuple(
            SearchEntry(tid, label, ORGANISM_SYNONYMS.get(tid, ()), "NCBITaxon")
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


def _by_id(field: str) -> dict[str, SearchEntry]:
    with _BUILD_LOCK:
        return _build_by_id(field)


@cache
def _build_by_id(field: str) -> dict[str, SearchEntry]:
    return {e.term_id: e for e in _field_index(field)}


def _interned_norm(text: str) -> str:
    n = _norm(text)
    return text if n == text else n


def _prepared(field: str) -> tuple[_Prepared, ...]:
    with _BUILD_LOCK:
        return _build_prepared(field)


@cache
def _build_prepared(field: str) -> tuple[_Prepared, ...]:
    return tuple(
        _Prepared(
            e,
            _interned_norm(e.term_id),
            _interned_norm(e.label),
            tuple((s, _interned_norm(s)) for s in e.synonyms),
            normalise(e.label),
            tuple((s, normalise(s)) for s in e.synonyms),
        )
        for e in _field_index(field)
    )


def _rank(p: _Prepared, q: str, tq: str) -> tuple[int, str | None] | None:
    if p.nid == q:
        return 0, None
    if p.nlabel == q:
        return 1, None
    for raw, s in p.nsyns:
        if s == q:
            return 2, raw
    label = p.tlabel
    if tq:
        if label == tq:
            return 3, None
        for raw, s in p.tsyns:
            if s == tq:
                return 3, raw
        if label.startswith(tq):
            return 4, None
        for raw, s in p.tsyns:
            if s.startswith(tq):
                return 5, raw
        if tq in label:
            return 6, None
        for raw, s in p.tsyns:
            if tq in s:
                return 7, raw
    return None


def _scored(field: str, nq: str, tq: str) -> list[tuple]:
    """(rank, label length, term id, matched synonym, entry) for each hit of one field."""
    scored = []
    for p in _prepared(field):
        r = _rank(p, nq, tq)
        if r is not None:
            scored.append((r[0], len(p.entry.label), p.entry.term_id, r[1], p.entry))
    return scored


def _hits(scored: list[tuple], limit: int) -> list[SearchHit]:
    scored.sort(key=lambda s: s[:3])
    return [
        SearchHit(e.term_id, e.label, e.synonyms, e.ontology, matched)
        for _, _, _, matched, e in scored[:limit]
    ]


def search_terms(field: str, q: str, limit: int = 20) -> list[SearchHit]:
    nq = _norm(q)
    if not nq:
        return []
    return _hits(_scored(field, nq, normalise(q)), limit)


def search_any_terms(q: str, limit: int = 20) -> list[SearchHit]:
    """Every field's allowed terms (organisms included), one hit per term id at its best rank."""
    nq = _norm(q)
    if not nq:
        return []
    tq = normalise(q)
    best: dict[str, tuple] = {}
    for field in FIELD_REFERENCES:
        for s in _scored(field, nq, tq):
            if s[2] not in best or s[:3] < best[s[2]][:3]:
                best[s[2]] = s
    return _hits(list(best.values()), limit)
