"""Tolerant matching of raw column values to a field's allowed ontology terms.

Used for suggestions: a wrong suggestion is worse than none, so ambiguous or loose matches
return None.
"""

import re
from dataclasses import dataclass
from functools import cache

_PLUS = re.compile(r"(?<=[a-z0-9])\+")
_MINUS = re.compile(r"(?<=[a-z0-9])[-−](?=\s|$|,)")
_SEPARATORS = re.compile(r"[_\-−/,.;:()\[\]'\"]+")

# Words a term may carry beyond the value ("Malignant" -> "malignant cell").
_GENERIC_EXTRA = frozenset({"cell", "stage", "positive"})
_MAX_EXTRA = 1


def normalise(text: str) -> str:
    t = text.casefold().strip()
    t = _PLUS.sub(" positive ", t)
    t = _MINUS.sub(" negative ", t)
    t = _SEPARATORS.sub(" ", t)
    tokens = []
    for w in t.split():
        if len(w) > 3 and w.endswith("s") and not w.endswith("ss"):
            w = w[:-1]
        tokens.append(w)
    return " ".join(tokens)


@dataclass(frozen=True)
class _Forms:
    entry: "object"  # SearchEntry
    ids: str
    texts: tuple[str, ...]  # normalised label and synonyms
    token_sets: tuple[frozenset[str], ...]


def _forms(field: str) -> tuple[_Forms, ...]:
    from cell_explorer_api.reference.search import _BUILD_LOCK

    with _BUILD_LOCK:
        return _build_forms(field)


@cache
def _build_forms(field: str) -> tuple[_Forms, ...]:
    from cell_explorer_api.reference.search import _field_index

    out = []
    for e in _field_index(field):
        texts = tuple(dict.fromkeys(normalise(t) for t in (e.label, *e.synonyms)))
        out.append(
            _Forms(e, normalise(e.term_id), texts, tuple(frozenset(t.split()) for t in texts))
        )
    return tuple(out)


def match_term(field: str, value: str):
    """Best allowed term of ``field`` for a raw value, or None (no match or a tie)."""
    v = normalise(value)
    if not v:
        return None
    vt = frozenset(v.split())
    exact = []
    tokens = []
    for f in _forms(field):
        if v == f.ids or v in f.texts:
            exact.append((0, f.entry))
            continue
        extras = [
            len(ts - vt)
            for ts in f.token_sets
            if vt <= ts and (ts - vt) <= _GENERIC_EXTRA and len(ts - vt) <= _MAX_EXTRA
        ]
        if extras:
            tokens.append((min(extras), f.entry))
    for candidates in (exact, tokens):
        if not candidates:
            continue
        candidates.sort(key=lambda c: (c[0], len(c[1].label), c[1].term_id))
        if len(candidates) > 1 and (candidates[0][0], len(candidates[0][1].label)) == (
            candidates[1][0],
            len(candidates[1][1].label),
        ):
            return None
        return candidates[0][1]
    return None
