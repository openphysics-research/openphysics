"""The `literature_entry` family: one buildable paper, with its notes.

Ordinary literature is identified by its normalized citation identity rather
than by a
row id or a folder name, so the same paper registered in two workspaces is one
object. The retrieved source material does not travel — it is reconstructed
from the citation — and neither does the paper's tier, which is the
workspace's own; the project-authored metadata does: relevance, tags, and the
note rows.

`restricted_literature_entry` is the same field list over the `do_not_build`
rows and reuses everything here.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from types import MappingProxyType
from typing import Any

from ...errors import NotFoundError
from . import _rows
from ..types import (
    CaptureContext,
    FamilyCategory,
    FamilyShape,
    ReferenceKind,
    SharedRow,
)


#: The citation-identity kind each `papers` identifier column supplies, in the
#: `paper_key` priority order: the first column a row carries names it.
IDENTITY_KINDS: tuple[tuple[str, str], ...] = (
    ("inspire_texkey", "texkey"),
    ("arxiv_id", "arxiv"),
    ("doi", "doi"),
)

#: The published column each identity kind maps back to.
COLUMN_BY_KIND: Mapping[str, str] = {kind: column for column, kind in IDENTITY_KINDS}

#: The literature family each `papers.build_policy` publishes under. A paper is
#: one unit across the two (ruling R19); the split between them lives here
#: (ruling R12).
FAMILY_BY_POLICY: Mapping[str, str] = MappingProxyType(
    {
        "buildable": "literature_entry",
        "do_not_build": "restricted_literature_entry",
    }
)

#: The family's rows of the Reference Classification table, keyed by published
#: field name. Fields the table does not name carry no reference.
REFERENCES: Mapping[str, ReferenceKind] = {
    "identity": "snapshot",
    "identifiers": "snapshot",
    "title": "prose",
    "authors": "prose",
    "abstract": "prose",
    "bibtex": "prose",
    "relevance": "prose",
    "tags": "prose",
    "notes[].target": "live",
    "notes[].name": "live",
    "notes[].note_id": "snapshot",
    "notes[].author_role": "snapshot",
}


def citation_identity(paper: Mapping[str, Any]) -> str:
    """The `<kind>:<value>` identity of one `papers` row.

    The highest-priority identifier the row carries, in the `paper_key` order.
    """
    for column, kind in IDENTITY_KINDS:
        value = paper.get(column)
        if value:
            return f"{kind}:{value}"
    raise NotFoundError(
        "A literature row must carry an inspire_texkey, an arxiv_id, or a doi."
    )


def parse_citation_identity(identity: str) -> dict[str, str]:
    """`{<column>: <value>}` for one citation identity.

    The value may itself hold colons — an INSPIRE texkey does — so only the
    first separates the kind from it.
    """
    kind, separator, value = identity.partition(":")
    column = COLUMN_BY_KIND.get(kind)
    if not separator or column is None or not value:
        raise NotFoundError(f"Not a citation identity: {identity!r}")
    return {column: value}


def papers_with_policy(
    context: CaptureContext, build_policy: str
) -> list[dict[str, Any]]:
    """Every `papers` row under ``build_policy``, sorted by citation identity."""
    with _rows.read_connection(context) as conn:
        papers = context.store.list_papers(conn=conn)
    rows = [
        paper for paper in papers if str(paper.get("build_policy")) == build_policy
    ]
    return sorted(rows, key=citation_identity)


def unit_ids_for_policy(
    context: CaptureContext, build_policy: str
) -> tuple[str, ...]:
    """The citation identities of every paper under ``build_policy``."""
    return tuple(
        citation_identity(paper)
        for paper in papers_with_policy(context, build_policy)
    )


def paper_for_identity(
    context: CaptureContext, unit_id: str, build_policy: str
) -> dict[str, Any]:
    """The `papers` row one unit id names, refusing a row of the other policy."""
    with _rows.read_connection(context) as conn:
        paper = context.store.find_paper(parse_citation_identity(unit_id), conn=conn)
    if paper is None or str(paper.get("build_policy")) != build_policy:
        raise NotFoundError(f"No {build_policy} literature entry: {unit_id}")
    return paper


def serialize_paper(context: CaptureContext, paper: Mapping[str, Any]) -> dict[str, Any]:
    """One `papers` row and its children as the family's published object."""
    identifiers = {
        column: str(paper[column])
        for column, _kind in IDENTITY_KINDS
        if paper.get(column)
    }
    authors = [
        {"position": position, "name": str(name)}
        for position, name in enumerate(paper.get("authors") or [])
    ]
    with _rows.read_connection(context) as conn:
        paper_notes = context.store.list_paper_notes(
            paper_id=int(paper["paper_id"]), limit=None, conn=conn
        )
    notes = [
        {
            "note_id": str(note["note_id"]),
            "author_role": str(note.get("author_role") or ""),
            "author_user": str(note.get("author_user") or ""),
            "name": Path(str(note.get("file_path") or "")).name,
            "target": note.get("target_id"),
            "created_at": note.get("created_at"),
            "updated_at": note.get("updated_at"),
        }
        for note in sorted(paper_notes, key=lambda note: str(note["note_id"]))
    ]
    return {
        "identity": citation_identity(paper),
        "identifiers": identifiers,
        "title": str(paper.get("title") or ""),
        "authors": authors,
        "abstract": str(paper.get("abstract") or ""),
        "publication_year": paper.get("publication_year"),
        "bibtex": str(paper.get("bibtex") or ""),
        "relevance": paper.get("relevance"),
        "build_policy": str(paper.get("build_policy")),
        "tags": sorted(str(tag) for tag in (paper.get("tags") or [])),
        "notes": notes,
        "added_at": paper.get("added_at"),
        "updated_at": paper.get("updated_at"),
    }


def deserialize_entry(
    payload: Mapping[str, Any], family: str = "literature_entry"
) -> SharedRow:
    """One published object as the row `apply_shared_literature_entries` takes.

    The identifiers flatten into their own columns and the three child
    collections keep their published shapes: `notes[].target` stays a Goal
    identity and `notes[].name` a file name within the paper's folder, both of
    which the owner resolves against the receiving workspace. The object is
    checked against the field list first, `identifiers` carrying the identifier
    columns the paper holds.
    """
    _rows.check_shape(
        payload,
        family,
        {
            "identity": _rows.TEXT,
            "identifiers": _rows.record(
                {column: _rows.TEXT for column, _kind in IDENTITY_KINDS},
                optional=[column for column, _kind in IDENTITY_KINDS],
            ),
            "title": _rows.TEXT,
            "authors": _rows.records({"position": _rows.INTEGER, "name": _rows.TEXT}),
            "abstract": _rows.TEXT,
            "publication_year": _rows.nullable(_rows.INTEGER),
            "bibtex": _rows.TEXT,
            "relevance": _rows.nullable(_rows.TEXT),
            "build_policy": _rows.TEXT,
            "tags": _rows.TEXT_LIST,
            "notes": _rows.records(
                {
                    "note_id": _rows.TEXT,
                    "author_role": _rows.TEXT,
                    "author_user": _rows.TEXT,
                    "name": _rows.TEXT,
                    "target": _rows.nullable(_rows.TEXT),
                    "created_at": _rows.TEXT,
                    "updated_at": _rows.TEXT,
                }
            ),
            "added_at": _rows.TEXT,
            "updated_at": _rows.TEXT,
        },
    )
    identifiers = payload["identifiers"]
    row: dict[str, Any] = {
        column: identifiers.get(column) for column, _kind in IDENTITY_KINDS
    }
    row.update(
        {
            "title": payload.get("title"),
            "abstract": payload.get("abstract"),
            "publication_year": payload.get("publication_year"),
            "bibtex": payload.get("bibtex"),
            "relevance": payload.get("relevance"),
            "build_policy": payload.get("build_policy"),
            "added_at": payload.get("added_at"),
            "updated_at": payload.get("updated_at"),
            "authors": [dict(entry) for entry in payload["authors"]],
            "tags": list(payload["tags"]),
            "notes": [dict(note) for note in payload["notes"]],
        }
    )
    return row


class _LiteratureEntryFamily:
    """Ordinary literature: the `buildable` rows of the paper catalog."""

    name = "literature_entry"
    category: FamilyCategory = "research_state"
    shape: FamilyShape = "unit"
    APPLY: str | None = "apply_shared_literature_entries"
    references = REFERENCES
    build_policy = "buildable"

    def unit_ids(self, context: CaptureContext) -> tuple[str, ...]:
        return unit_ids_for_policy(context, self.build_policy)

    def serialize(self, context: CaptureContext, unit_id: str) -> Mapping[str, Any]:
        return serialize_paper(
            context, paper_for_identity(context, unit_id, self.build_policy)
        )

    def deserialize(self, payload: Mapping[str, Any]) -> SharedRow:
        return deserialize_entry(payload, self.name)


FAMILY = _LiteratureEntryFamily()

#: The store method that takes this family's rows (`sharing.md` §"Bulk helpers
#: and their order", step 11).
APPLY = FAMILY.APPLY


__all__ = [
    "APPLY",
    "COLUMN_BY_KIND",
    "FAMILY",
    "FAMILY_BY_POLICY",
    "IDENTITY_KINDS",
    "REFERENCES",
    "citation_identity",
    "deserialize_entry",
    "paper_for_identity",
    "papers_with_policy",
    "parse_citation_identity",
    "serialize_paper",
    "unit_ids_for_policy",
]
