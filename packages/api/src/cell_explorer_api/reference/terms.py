"""Load ontology terms and their ancestors into the catalog on demand."""

from collections.abc import Iterable

from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from cell_explorer_api.db.models import OntologyTerm, ReferenceRelease, TermAncestor
from cell_explorer_api.reference.files import read_ontology
from cell_explorer_api.reference.releases import ONTOLOGY_NAMES


class UnknownTermError(ValueError):
    def __init__(self, term_id: str):
        super().__init__(f"unknown term: {term_id}")
        self.term_id = term_id


async def active_release(
    session: AsyncSession, kind: str, name: str, organism: str | None = None
) -> ReferenceRelease:
    query = select(ReferenceRelease).where(
        ReferenceRelease.kind == kind,
        ReferenceRelease.name == name,
        ReferenceRelease.organism == organism,
        ReferenceRelease.active == True,  # noqa: E712
    )
    release = (await session.exec(query)).first()
    if release is None:
        raise LookupError(f"no active {kind} release for {name}")
    return release


async def ensure_terms(session: AsyncSession, ontology: str, term_ids: Iterable[str]) -> None:
    """Add the terms, their ancestors and the ancestor links to the active release.

    Rows already present are kept. An id missing from the file raises before
    anything is added. Flushes; the caller commits.
    """
    if ontology not in ONTOLOGY_NAMES:
        raise ValueError(f"unknown ontology: {ontology}")
    release = await active_release(session, "ontology", ontology)
    requested = list(dict.fromkeys(term_ids))
    file_terms = read_ontology(ontology)
    for term_id in requested:
        if term_id not in file_terms:
            raise UnknownTermError(term_id)

    have_terms = set((await session.exec(
        select(OntologyTerm.term_id).where(OntologyTerm.release_id == release.id)
    )).all())
    have_links = set((await session.exec(
        select(TermAncestor.term_id, TermAncestor.ancestor_id)
        .where(TermAncestor.release_id == release.id)
    )).all())

    for term_id in requested:
        term = file_terms[term_id]
        ancestors = [a for a in term.ancestors if a in file_terms]  # every link has a term row
        for needed in (term, *(file_terms[a] for a in ancestors)):
            if needed.term_id not in have_terms:
                have_terms.add(needed.term_id)
                session.add(OntologyTerm(
                    release_id=release.id, term_id=needed.term_id, label=needed.label,
                    deprecated=needed.deprecated, replaced_by=needed.replaced_by,
                ))
        for ancestor_id in ancestors:
            if (term_id, ancestor_id) not in have_links:
                have_links.add((term_id, ancestor_id))
                session.add(TermAncestor(
                    release_id=release.id, term_id=term_id, ancestor_id=ancestor_id,
                ))
    await session.flush()
