"""Share-link parsing for the wizard's chat-transcript import.

A pasted URL resolves against a small source registry keyed by host.
Supported sources parse to a
:class:`ShareLink` the fetch layer can act on; anything else raises
:class:`ShareLinkError` naming the sources that are — the daemon fetches only
from known chat-share domains.

``ShareLink.supported`` and the ``unsupported`` verdict it feeds are the shape
for a source that is recognized but cannot be fetched. No source is in that
state today.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import urlparse

from ..errors import OpenPhysicsError


class ChatImportError(OpenPhysicsError):
    """Base error for the chat share-link import pipeline."""


class ShareLinkError(ChatImportError):
    """The pasted text is not a usable chat share link."""


class UnsupportedSourceError(ChatImportError):
    """The link belongs to a recognized source the pipeline cannot fetch."""


class ShareFetchError(ChatImportError):
    """Fetching or extracting the shared conversation failed."""


SOURCE_LABELS: dict[str, str] = {
    "chatgpt": "ChatGPT",
    "claude": "Claude",
}

SUPPORTED_SOURCES: tuple[str, ...] = ("chatgpt", "claude")

_CHATGPT_HOSTS = frozenset(
    {"chatgpt.com", "www.chatgpt.com", "chat.openai.com", "www.chat.openai.com"}
)
_CLAUDE_HOSTS = frozenset({"claude.ai", "www.claude.ai"})

_CHATGPT_SHARE_PATH = re.compile(r"^/share/(?P<id>[0-9a-fA-F][0-9a-fA-F-]{9,63})/?$")
_CLAUDE_SHARE_PATH = re.compile(r"^/share/(?P<id>[0-9a-fA-F-]{32,36})/?$")


@dataclass(frozen=True, slots=True)
class ShareLink:
    """A parsed, canonicalized chat share link."""

    source: str
    share_id: str
    canonical_url: str
    supported: bool
    unsupported_reason: str | None = None


def parse_share_link(url: str) -> ShareLink:
    """Parse a pasted share URL into a :class:`ShareLink`.

    Tolerates surrounding whitespace and a missing scheme. Raises
    :class:`ShareLinkError` for hosts outside the source registry and for
    recognized hosts whose path is not a share link (e.g. a private
    ``chatgpt.com/c/…`` conversation URL).
    """
    text = (url or "").strip()
    if not text:
        raise ShareLinkError("Empty share link.")
    if "://" not in text:
        text = f"https://{text}"
    parsed = urlparse(text)
    host = (parsed.hostname or "").lower()
    path = parsed.path or ""

    if host in _CHATGPT_HOSTS:
        match = _CHATGPT_SHARE_PATH.match(path)
        if not match:
            raise ShareLinkError(
                "That ChatGPT URL is not a share link. In ChatGPT use "
                "Share → Copy link, which produces chatgpt.com/share/…"
            )
        share_id = match.group("id").lower()
        return ShareLink(
            source="chatgpt",
            share_id=share_id,
            canonical_url=f"https://chatgpt.com/share/{share_id}",
            supported=True,
        )

    if host in _CLAUDE_HOSTS:
        match = _CLAUDE_SHARE_PATH.match(path)
        if not match:
            raise ShareLinkError(
                "That claude.ai URL is not a share link. In Claude use "
                "Share → Copy link, which produces claude.ai/share/…"
            )
        share_id = match.group("id").lower()
        return ShareLink(
            source="claude",
            share_id=share_id,
            canonical_url=f"https://claude.ai/share/{share_id}",
            supported=True,
        )

    supported = " or ".join(
        f"{SOURCE_LABELS[s]} ({_EXAMPLE_BY_SOURCE[s]})" for s in SUPPORTED_SOURCES
    )
    raise ShareLinkError(f"Not a recognized chat share link. Supported: {supported}.")


_EXAMPLE_BY_SOURCE = {
    "chatgpt": "chatgpt.com/share/…",
    "claude": "claude.ai/share/…",
}
