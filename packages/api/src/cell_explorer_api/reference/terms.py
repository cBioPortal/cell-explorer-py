"""Load ontology terms and their ancestors into the catalog on demand."""

import asyncio
from collections.abc import Iterable

from sqlalchemy.dialects import postgresql, sqlite
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from cell_explorer_api.db.models import OntologyTerm, ReferenceRelease, TermAncestor
from cell_explorer_api.reference.files import read_ontology
from cell_explorer_api.reference.releases import ONTOLOGY_NAMES, reference_file

_CHUNK = 1000


class UnknownTermError(ValueError):
    def __init__(self, term_id: str):
        super().__init__(f"unknown term: {term_id}")
        self.term_id = term_id


class ReleaseMismatchError(RuntimeError):
    """The active release is not the version of the vendored file on disk."""

    def __init__(self, ontology: str, db_version: str, file_version: str):
        super().__init__(
            f"{ontology} release in the database is {db_version}, vendored file is {file_version}"
        )
        self.ontology = ontology
        self.db_version = db_version
        self.file_version = file_version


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
    file_version = reference_file("ontology", ontology).version
    if release.version != file_version:
        raise ReleaseMismatchError(ontology, release.version, file_version)
    requested = list(dict.fromkeys(term_ids))
    file_terms = await asyncio.to_thread(read_ontology, ontology)  # sync parse, keep off the loop
    for term_id in requested:
        if term_id not in file_terms:
            raise UnknownTermError(term_id)

    term_rows: dict[str, dict] = {}
    link_rows: dict[tuple[str, str], dict] = {}
    for term_id in requested:
        term = file_terms[term_id]
        ancestors = [a for a in term.ancestors if a in file_terms]  # every link has a term row
        for needed in (term, *(file_terms[a] for a in ancestors)):
            term_rows.setdefault(needed.term_id, {
                "release_id": release.id, "term_id": needed.term_id, "label": needed.label,
                "deprecated": needed.deprecated, "replaced_by": needed.replaced_by,
            })
        for ancestor_id in ancestors:
            link_rows.setdefault((term_id, ancestor_id), {
                "release_id": release.id, "term_id": term_id, "ancestor_id": ancestor_id,
            })

    # Skip rows another session already wrote or is writing: safe under concurrent admins.
    insert = _dialect_insert(session)
    for table, rows, key in (
        (OntologyTerm.__table__, list(term_rows.values()), ["release_id", "term_id"]),
        (TermAncestor.__table__, list(link_rows.values()), ["release_id", "term_id", "ancestor_id"]),
    ):
        for start in range(0, len(rows), _CHUNK):  # stay under the driver's bind-parameter limit
            await session.exec(
                insert(table).values(rows[start:start + _CHUNK])
                .on_conflict_do_nothing(index_elements=key)
            )
    await session.flush()


def _dialect_insert(session: AsyncSession):
    name = session.get_bind().dialect.name
    if name == "postgresql":
        return postgresql.insert
    if name == "sqlite":
        return sqlite.insert
    raise RuntimeError(f"unsupported database dialect: {name}")
