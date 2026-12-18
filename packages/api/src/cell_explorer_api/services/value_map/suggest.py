"""Suggest ontology terms or placeholders for a field's raw values (pure, CPU-bound).

Rules, first that applies wins: ids from the file, placeholder words, tolerant term match.
Call via ``asyncio.to_thread``.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Literal

from cell_explorer_api.reference.fields import field_reference
from cell_explorer_api.reference.matching import match_term, normalise
from cell_explorer_api.reference.search import allowed_term

Source = Literal["file_ids", "placeholder", "term_match"]

SOURCE_RANK = {"file_ids": 0, "placeholder": 1, "term_match": 2}

_UNKNOWN_WORDS = frozenset({"unknown", "unassigned", "unclassified", "?", ""})
_NA_WORDS = frozenset({"na", "n a", "none", "not applicable"})
_HEALTHY_WORDS = frozenset({"normal", "healthy", "control"})
_TRUE_WORDS = frozenset({"true", "yes", "1", "primary"})
_FALSE_WORDS = frozenset({"false", "no", "0", "derived"})

_HEALTHY_DISEASE_TERM = "PATO:0000461"


@dataclass(frozen=True)
class Suggestion:
    target: str
    source: Source


def _boolean(text: str) -> str | None:
    n = normalise(text)
    if n in _TRUE_WORDS:
        return "true"
    if n in _FALSE_WORDS:
        return "false"
    return None


def _placeholder(field: str, normalised: str, placeholders: tuple[str, ...]) -> str | None:
    if normalised in _UNKNOWN_WORDS:
        return "unknown" if "unknown" in placeholders else None
    if normalised in _NA_WORDS:
        if "na" in placeholders:
            return "na"
        return "unknown" if "unknown" in placeholders else None
    if normalised in _HEALTHY_WORDS:
        if field == "cancer_type" and "na" in placeholders:
            return "na"
        if field == "disease":
            return _HEALTHY_DISEASE_TERM
    return None


def suggest(
    field: str,
    values: Sequence[str],
    id_pairs: Mapping[str, Sequence[str]] | None,
) -> dict[str, Suggestion]:
    is_primary = field == "is_primary"
    ref = field_reference(field)
    if ref is None and not is_primary:
        return {}
    out: dict[str, Suggestion] = {}
    for value in values:
        ids = (id_pairs or {}).get(value) or ()
        if len(ids) == 1:
            if is_primary:
                b = _boolean(ids[0])
                if b:
                    out[value] = Suggestion(b, "file_ids")
                    continue
            elif allowed_term(field, ids[0]):
                out[value] = Suggestion(ids[0], "file_ids")
                continue
        if is_primary:
            b = _boolean(value)
            if b:
                out[value] = Suggestion(b, "term_match")
            continue
        p = _placeholder(field, normalise(value), ref.placeholders)
        if p:
            out[value] = Suggestion(p, "placeholder")
            continue
        entry = match_term(field, value)
        if entry:
            out[value] = Suggestion(entry.term_id, "term_match")
    return out
