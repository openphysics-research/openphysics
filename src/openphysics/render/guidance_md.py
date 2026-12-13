"""Canonical markdown for standing project guidance.

Single source of truth shared by the on-disk mirror
(``store.render_project_guidance`` writes
``.openphysics/generated/project_guidance.md``) and the agent-facing brief
subscription (``formatting.format_project_guidance``). A leaf renderer with no
``store`` or ``formatting`` dependency, so both layers import it downward
without a dependency-direction cycle.
"""

from __future__ import annotations

from collections.abc import Sequence


def render_guidance_markdown(entries: Sequence[tuple[str | None, str | None]]) -> str:
    """Render enabled project-guidance ``(title, content)`` pairs as the canonical
    flat markdown.

    ``entries`` is the enabled entries already in display order. Callers
    normalize their own source into these pairs (the store from DB rows, the
    formatter from the structured guidance dict).
    """
    lines = [
        "# Project Guidance",
        "",
        "Standing project guidance rendered by OpenPhysics.",
        "",
    ]
    if not entries:
        lines.append("_No enabled project guidance entries._")
    else:
        for title, content in entries:
            title = (title or "").strip()
            content = (content or "").rstrip()
            if title:
                lines.extend([f"## {title}", "", content, ""])
            else:
                lines.extend([content, ""])
    return "\n".join(lines).rstrip() + "\n"
