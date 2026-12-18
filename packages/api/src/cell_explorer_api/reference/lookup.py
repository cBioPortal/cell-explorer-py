"""Whole-ontology term lookup and term detail (admin).

Each ontology is parsed once, on first use, and kept for the life of the process.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from threading import Lock

from cell_explorer_api.reference.fields import FIELD_REFERENCES, ORGANISM_LABELS
from cell_explorer_api.reference.files import RawTerm, read_ontology
from cell_explorer_api.reference.matching import normalise
from cell_explorer_api.reference.releases import ONTOLOGY_NAMES, reference_file
from cell_explorer_api.reference.search import (
    SearchEntry,
    _interned_norm,
    _norm,
    _Prepared,
    _rank,
    allowed_term,
)


@dataclass(frozen=True)
class LookupHit:
    term_id: str
    label: str
    matched: str | None
    deprecated: bool
    fields: tuple[str, ...]


@dataclass(frozen=True)
class TermRef:
    term_id: str
    label: str


@dataclass(frozen=True)
class TermDetail:
    term_id: str
    label: str
    ontology: str
    description: str | None
    synonyms: list[str]
    deprecated: bool
    replaced_by: str | None
    parents: list[TermRef]
    fields: list[str]
    term_url: str | None


_LOCK = Lock()
_CACHE: dict[str, tuple[Mapping[str, RawTerm], tuple[_Prepared, ...]]] = {}


def _loaded(name: str) -> tuple[Mapping[str, RawTerm], tuple[_Prepared, ...]]:
    cached = _CACHE.get(name)
    if cached is not None:
        return cached
    with _LOCK:
        if name not in _CACHE:
            terms = read_ontology(name)
            prepared = tuple(
                _Prepared(
                    SearchEntry(t.term_id, t.label, t.synonyms, name),
                    _interned_norm(t.term_id),
                    _interned_norm(t.label),
                    tuple((s, _interned_norm(s)) for s in t.synonyms),
                    normalise(t.label),
                    tuple((s, normalise(s)) for s in t.synonyms),
                )
                for t in terms.values()
            )
            _CACHE[name] = (terms, prepared)
        return _CACHE[name]


def ontology_terms(name: str) -> Mapping[str, RawTerm]:
    return _loaded(name)[0]


def _fields_for(name: str, term_id: str) -> tuple[str, ...]:
    return tuple(
        f.field
        for f in FIELD_REFERENCES.values()
        if name in f.ontologies and allowed_term(f.field, term_id) is not None
    )


def search_ontology(name: str, q: str, limit: int = 20) -> list[LookupHit]:
    nq = _norm(q)
    if not nq:
        return []
    terms, prepared = _loaded(name)
    tq = normalise(q)
    scored = []
    for p in prepared:
        r = _rank(p, nq, tq)
        if r is not None:
            e = p.entry
            scored.append(
                (r[0], terms[e.term_id].deprecated, len(e.label), e.term_id, r[1])
            )
    scored.sort(key=lambda s: s[:4])
    return [
        LookupHit(tid, terms[tid].label, matched, dep, _fields_for(name, tid))
        for _, dep, _, tid, matched in scored[:limit]
    ]


def _ontology_of(term_id: str) -> str | None:
    if ":" not in term_id:
        return "OncoTree"
    prefix = term_id.split(":", 1)[0]
    if prefix == "NCBITaxon":
        return prefix
    return prefix if prefix in ONTOLOGY_NAMES and prefix != "OncoTree" else None


def _term_url(name: str, term_id: str) -> str | None:
    pattern = reference_file("ontology", name).term_url
    if not pattern:
        return None
    return pattern.replace("{local}", term_id.replace(":", "_")).replace(
        "{id}", term_id
    )


def term_detail(term_id: str) -> TermDetail | None:
    name = _ontology_of(term_id)
    if name is None:
        return None
    if name == "NCBITaxon":
        label = ORGANISM_LABELS.get(term_id)
        if label is None:
            return None
        fields = [
            f.field
            for f in FIELD_REFERENCES.values()
            if not f.ontologies and allowed_term(f.field, term_id) is not None
        ]
        return TermDetail(term_id, label, name, None, [], False, None, [], fields, None)
    terms = ontology_terms(name)
    t = terms.get(term_id)
    if t is None:
        return None
    return TermDetail(
        term_id=t.term_id,
        label=t.label,
        ontology=name,
        description=t.description,
        synonyms=list(t.synonyms),
        deprecated=t.deprecated,
        replaced_by=t.replaced_by,
        parents=[
            TermRef(p, terms[p].label)
            for p in t.parents
            if p in terms and (name == "OncoTree" or p.startswith(f"{name}:"))
        ],
        fields=list(_fields_for(name, term_id)),
        term_url=_term_url(name, term_id),
    )
