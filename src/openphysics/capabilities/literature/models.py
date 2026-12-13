"""Model helpers for the OpenPhysics literature catalog."""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from typing import Any


IDENTIFIER_PRIORITY: tuple[str, ...] = ("inspire_texkey", "arxiv_id", "doi")

_ARXIV_RE = re.compile(
    r"""
    ^(?:
        \d{4}\.\d{4,5}(?:v\d+)?
        |
        [a-z-]+(?:\.[A-Z]{2})?/\d{7}(?:v\d+)?
    )$
    """,
    re.IGNORECASE | re.VERBOSE,
)
_ARXIV_VERSION_RE = re.compile(r"v\d+$", re.IGNORECASE)
_DOI_RE = re.compile(r"^(?:doi:\s*)?10\.\S+/\S+$", re.IGNORECASE)
_RESERVED_DEVICE_NAMES = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}


@dataclass(slots=True)
class Identifiers:
    """All known identifiers for a paper. At least one must be set."""

    inspire_texkey: str | None = None
    arxiv_id: str | None = None
    doi: str | None = None

    def canonical(self) -> tuple[str, str]:
        for kind in IDENTIFIER_PRIORITY:
            value = getattr(self, kind)
            if value:
                return kind, value
        raise ValueError("Identifiers has no non-empty field.")

    @property
    def paper_key(self) -> str:
        return self.canonical()[1]

    def folder_base(self) -> str:
        return sanitize_folder(self.paper_key)

    def to_dict(self) -> dict[str, str]:
        return {key: value for key, value in asdict(self).items() if value}


@dataclass(slots=True)
class Paper:
    """A literature catalog row plus denormalized display fields."""

    identifiers: Identifiers
    folder: str
    title: str
    authors: list[str] = field(default_factory=list)
    abstract: str = ""
    publication_year: int | None = None
    bibtex: str = ""
    relevance: str | None = None
    tier: int = 1
    build_policy: str = "buildable"
    main_tex: str | None = None
    # Whether this paper's equation numbers can be indexed, decided at
    # source-fetch time. ``None`` until a source fetch has run.
    eq_index_status: str | None = None
    added_at: str = ""
    updated_at: str = ""
    tags: list[str] = field(default_factory=list)
    old_folders: list[str] = field(default_factory=list)
    paper_id: int | None = None

    @property
    def paper_key(self) -> str:
        return self.identifiers.paper_key

    def to_store_dict(self) -> dict[str, Any]:
        return {
            "paper_id": self.paper_id,
            "inspire_texkey": self.identifiers.inspire_texkey,
            "arxiv_id": self.identifiers.arxiv_id,
            "doi": self.identifiers.doi,
            "folder": self.folder or self.identifiers.folder_base(),
            "folder_base": self.identifiers.folder_base(),
            "title": self.title,
            "authors": list(self.authors),
            "abstract": self.abstract,
            "publication_year": self.publication_year,
            "bibtex": self.bibtex,
            "relevance": self.relevance,
            "tier": self.tier,
            "build_policy": self.build_policy,
            "main_tex": self.main_tex,
            "eq_index_status": self.eq_index_status,
            "added_at": self.added_at,
            "updated_at": self.updated_at,
            "tags": list(self.tags),
            "old_folders": list(self.old_folders),
        }

    def to_dict(self) -> dict[str, Any]:
        return {
            "paper_id": self.paper_id,
            "paper_key": self.paper_key,
            "identifiers": self.identifiers.to_dict(),
            "folder": self.folder,
            "title": self.title,
            "authors": list(self.authors),
            "abstract": self.abstract,
            "publication_year": self.publication_year,
            "bibtex": self.bibtex,
            "relevance": self.relevance,
            "tier": self.tier,
            "build_policy": self.build_policy,
            "main_tex": self.main_tex,
            "eq_index_status": self.eq_index_status,
            "added_at": self.added_at,
            "updated_at": self.updated_at,
            "tags": list(self.tags),
            "old_folders": list(self.old_folders),
        }

    def to_list_dict(self) -> dict[str, Any]:
        """Compact list-view projection of the catalog row.

        Omits the heavy ``authors`` / ``abstract`` / ``bibtex`` fields — a single
        HEP paper carries thousands of authors and blows a harness token cap — by
        collapsing the author list to ``first_three_authors`` + ``author_count``.
        Callers needing the full record use ``get_paper`` or ``list_papers`` with
        ``fields="all"``.
        """
        return {
            "paper_id": self.paper_id,
            "paper_key": self.paper_key,
            "identifiers": self.identifiers.to_dict(),
            "title": self.title,
            "publication_year": self.publication_year,
            "tier": self.tier,
            "build_policy": self.build_policy,
            "eq_index_status": self.eq_index_status,
            "tags": list(self.tags),
            "relevance": self.relevance,
            "folder": self.folder,
            "first_three_authors": list(self.authors[:3]),
            "author_count": len(self.authors),
            "added_at": self.added_at,
            "updated_at": self.updated_at,
        }

    @classmethod
    def from_store_dict(cls, data: dict[str, Any]) -> "Paper":
        identifiers = Identifiers(
            inspire_texkey=_clean_optional(data.get("inspire_texkey")),
            arxiv_id=_clean_optional(data.get("arxiv_id")),
            doi=_clean_optional(data.get("doi")),
        )
        return cls(
            paper_id=data.get("paper_id"),
            identifiers=identifiers,
            folder=str(data.get("folder") or identifiers.folder_base()),
            title=str(data.get("title") or ""),
            authors=[str(author) for author in data.get("authors", [])],
            abstract=str(data.get("abstract") or ""),
            publication_year=data.get("publication_year"),
            bibtex=str(data.get("bibtex") or ""),
            relevance=data.get("relevance"),
            tier=int(data.get("tier", 1)),
            build_policy=str(data.get("build_policy") or "buildable"),
            main_tex=data.get("main_tex"),
            eq_index_status=_clean_optional(data.get("eq_index_status")),
            added_at=str(data.get("added_at") or ""),
            updated_at=str(data.get("updated_at") or ""),
            tags=[str(tag) for tag in data.get("tags", [])],
            old_folders=[str(folder) for folder in data.get("old_folders", [])],
        )


@dataclass(slots=True)
class SearchHit:
    """A compact literature search/citation result."""

    identifiers: Identifiers
    title: str
    authors: list[str] = field(default_factory=list)
    abstract: str = ""
    publication_year: int | None = None
    citation_count: int | None = None
    url: str = ""
    recid: int | None = None

    @property
    def paper_key(self) -> str:
        return self.identifiers.paper_key

    def to_dict(self, *, include_abstract: bool = True) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "paper_key": self.paper_key,
            "identifiers": self.identifiers.to_dict(),
            "title": self.title,
            "authors": list(self.authors),
        }
        if self.publication_year is not None:
            payload["publication_year"] = self.publication_year
        if self.citation_count is not None:
            payload["citation_count"] = self.citation_count
        if self.url:
            payload["url"] = self.url
        if self.recid is not None:
            payload["recid"] = self.recid
        if include_abstract and self.abstract.strip():
            payload["abstract"] = truncate(self.abstract)
        return payload


def parse_identifier(identifier: str) -> Identifiers:
    """Best-effort local identifier parser for catalog lookup.

    arXiv ids canonicalize to the bare, unversioned form — ``arXiv:`` prefixes
    and ``vN`` suffixes are stripped, matching the form the extractor regexes
    below capture and the catalog stores. Exact-equality lookups and the
    resolve/fetch paths therefore see one spelling per paper.
    """

    value = identifier.strip()
    if not value:
        raise ValueError("identifier must be non-empty.")
    doi_value = value[4:].strip() if value.lower().startswith("doi:") else value
    if _DOI_RE.match(value):
        return Identifiers(doi=doi_value)
    arxiv_value = value[6:].strip() if value.lower().startswith("arxiv:") else value
    if _ARXIV_RE.match(arxiv_value):
        return Identifiers(arxiv_id=_ARXIV_VERSION_RE.sub("", arxiv_value))
    if ":" in value and " " not in value and "/" not in value:
        return Identifiers(inspire_texkey=value)
    raise ValueError(f"Cannot interpret identifier {identifier!r}.")


# Free-text paper-reference extraction: scan project text (research
# question + conventions) for paper identifiers the daemon can register
# deterministically. Each captured group is a form the literature resolver /
# `parse_identifier` accepts (bare arXiv id, bare DOI, INSPIRE texkey).
_ARXIV_URL_RE = re.compile(
    r"arxiv\.org/(?:abs|pdf)/"
    r"(\d{4}\.\d{4,5}|[a-z-]+(?:\.[A-Z]{2})?/\d{7})(?:v\d+)?",
    re.IGNORECASE,
)
_ARXIV_NEW_RE = re.compile(
    r"(?:\barxiv:\s*)?(?<!\d)(\d{4}\.\d{4,5})(?:v\d+)?(?!\d)",
    re.IGNORECASE,
)
_ARXIV_OLD_RE = re.compile(
    r"\b([a-z]+(?:-[a-z]+)?(?:\.[A-Z]{2})?/\d{7})(?:v\d+)?\b",
    re.IGNORECASE,
)
_DOI_SCAN_RE = re.compile(
    r"(?:doi:\s*|doi\.org/)?\b(10\.\d{4,9}/[^\s\"'<>]+)",
    re.IGNORECASE,
)
_INSPIRE_SCAN_RE = re.compile(r"\b([A-Za-z][A-Za-z'\-]*:\d{4}[a-z]{2,3})\b")


def extract_paper_identifiers(text: str) -> list[str]:
    """Extract paper identifiers referenced in free project text.

    Scans for arXiv URLs and bare ids, DOIs (bare or ``doi:``/``doi.org``
    prefixed), and INSPIRE texkeys. Returns an ordered, de-duplicated list of
    canonical identifier strings the literature resolver accepts. Higher-
    confidence forms (arXiv URLs, DOIs, INSPIRE keys) are scanned before bare
    arXiv ids so a bare-id match inside an already-captured URL is deduped away.
    """
    if not text:
        return []
    found: list[str] = []
    seen: set[str] = set()

    def _add(identifier: str) -> None:
        cleaned = identifier.strip().rstrip(".,;:)]}")
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            found.append(cleaned)

    for pattern in (
        _ARXIV_URL_RE,
        _DOI_SCAN_RE,
        _INSPIRE_SCAN_RE,
        _ARXIV_OLD_RE,
        _ARXIV_NEW_RE,
    ):
        for match in pattern.finditer(text):
            _add(match.group(1))
    return found


def sanitize_folder(value: str) -> str:
    """Return a cross-platform-safe folder base for a paper identifier."""

    cleaned = "".join(_safe_folder_char(char) for char in value.strip())
    cleaned = re.sub(r"_+", "_", cleaned).strip(" ._")
    if not cleaned:
        cleaned = "paper"
    device_stem = cleaned.split(".", 1)[0].upper()
    if device_stem in _RESERVED_DEVICE_NAMES:
        cleaned = f"{cleaned}_"
    return cleaned


def truncate(text: str, *, limit: int = 5000) -> str:
    """Cap ``text`` at ``limit`` chars, backing off to a word boundary.

    Preserves internal whitespace/newlines (unlike a whitespace-collapsing
    snippet) so multi-paragraph text keeps its structure; only the tail is
    cut, at the last space within the limit rather than mid-word.
    """
    cleaned = text.strip()
    if len(cleaned) <= limit:
        return cleaned
    cut = cleaned[: max(0, limit - 3)]
    boundary = cut.rfind(" ")
    if boundary > 0:
        cut = cut[:boundary]
    return cut.rstrip() + "..."


def _safe_folder_char(char: str) -> str:
    if ord(char) < 32 or char in ':<>"|?*/\\':
        return "_"
    return char


def _clean_optional(value: Any) -> str | None:
    if value is None:
        return None
    cleaned = str(value).strip()
    return cleaned or None
