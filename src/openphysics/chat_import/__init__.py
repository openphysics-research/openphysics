"""Chat share-link import: web-UI conversations → reviewable project artifacts.

Pipeline: a pasted share URL parses against the source registry (:mod:`.links`), fetches with a
browser-profile transport (:mod:`.fetch`, prefetched at add-time and cached by
the service layer), then at init normalizes to visible turns (:mod:`.normalize`)
and renders the cleaned Markdown copy (:mod:`.render`).
"""

from .fetch import DEFAULT_TIMEOUT, FetchedShare, fetch_share
from .links import (
    SOURCE_LABELS,
    SUPPORTED_SOURCES,
    ChatImportError,
    ShareFetchError,
    ShareLink,
    ShareLinkError,
    UnsupportedSourceError,
    parse_share_link,
)
from .normalize import ChatDocument, Turn, normalize_conversation
from .prefetch import PrefetchOutcome, SharePrefetchCache, shared_prefetch_cache
from .render import normalize_math_delimiters, render_markdown, slug_for_title

__all__ = [
    "DEFAULT_TIMEOUT",
    "SOURCE_LABELS",
    "SUPPORTED_SOURCES",
    "ChatDocument",
    "ChatImportError",
    "FetchedShare",
    "PrefetchOutcome",
    "SharePrefetchCache",
    "ShareFetchError",
    "ShareLink",
    "ShareLinkError",
    "Turn",
    "UnsupportedSourceError",
    "fetch_share",
    "shared_prefetch_cache",
    "normalize_conversation",
    "normalize_math_delimiters",
    "parse_share_link",
    "render_markdown",
    "slug_for_title",
]
