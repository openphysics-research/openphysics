"""Cleaned-transcript Markdown rendering.

The output is plain Markdown with ``$``/``$$`` math delimiters, so the file
renders in any Markdown+KaTeX preview (VS Code's built-in preview included)
with zero extra tooling.
"""

from __future__ import annotations

import re

from .links import SOURCE_LABELS
from .normalize import ChatDocument

_ROLE_HEADINGS = {"user": "## User", "assistant": "## Assistant"}
_FENCE_SPLIT_RE = re.compile(r"(```.*?```|~~~.*?~~~)", re.DOTALL)
_SLUG_MAX = 60


def slug_for_title(title: str) -> str:
    """Path-safe directory slug from a conversation title (cosmetic only)."""
    cleaned = re.sub(r"[^a-z0-9]+", "-", title.casefold()).strip("-")
    if len(cleaned) > _SLUG_MAX:
        cleaned = cleaned[:_SLUG_MAX].rstrip("-")
    return cleaned or "chat"


def normalize_math_delimiters(text: str) -> str:
    r"""Rewrite ``\(…\)`` / ``\[…\]`` TeX delimiters to ``$…$`` / ``$$…$$``.

    Fenced code blocks pass through untouched; the sources emit the backslash
    delimiters in prose, which Markdown+KaTeX previews do not typeset.
    """
    segments = _FENCE_SPLIT_RE.split(text)
    for i, segment in enumerate(segments):
        if segment.startswith(("```", "~~~")):
            continue
        segment = segment.replace(r"\(", "$").replace(r"\)", "$")
        segment = segment.replace(r"\[", "$$").replace(r"\]", "$$")
        segments[i] = segment
    return "".join(segments)


def render_markdown(document: ChatDocument, *, fetched_at: str) -> str:
    """Render the cleaned copy: a metadata header plus one section per turn."""
    source_label = SOURCE_LABELS.get(document.source, document.source)
    meta_lines = [
        f"> Imported {source_label} chat transcript.",
        f"> Source: {document.share_url}",
        f"> Fetched: {fetched_at}",
    ]
    if document.model:
        meta_lines.append(f"> Model: {document.model}")
    if document.created_at:
        meta_lines.append(f"> Conversation started: {document.created_at}")
    if document.omitted_count:
        meta_lines.append(
            f"> {document.omitted_count} tool/reasoning message"
            f"{'s' if document.omitted_count != 1 else ''} omitted — "
            "the full payload is in raw.json alongside this file."
        )

    sections = [f"# {document.title}", "\n".join(meta_lines)]
    for turn in document.turns:
        heading = _ROLE_HEADINGS.get(turn.role, f"## {turn.role.title()}")
        sections.append(f"{heading}\n\n{normalize_math_delimiters(turn.text)}")
    return "\n\n".join(sections) + "\n"
