"""Formatters for standing project guidance (dual-use — see audience tags)."""

from __future__ import annotations

from typing import Any, Mapping

from ..render.guidance_md import render_guidance_markdown
from ._style import error_block, one_line


def format_project_guidance(guidance: Mapping[str, Any]) -> str:
    """Render the structured project-guidance dict as agent-readable markdown.

    Input shape matches ``store.get_project_guidance()``: ``{guidance_id,
    rendered_path, entries: [{title, content, enabled, ...}, ...]}``. Only
    enabled entries are rendered, ordered by their ``ordering`` field (callers
    are expected to pass the entries in order; the store query already does so).
    The markdown is the form of the on-disk mirror at
    ``.openphysics/generated/project_guidance.md`` — both go through the shared
    :func:`render_guidance_markdown` renderer — over the entries handed in: a
    brief's startup hands the entries addressed to its member, the mirror holds
    every enabled entry.
    """
    entries = [entry for entry in guidance.get("entries", []) if entry.get("enabled")]
    return render_guidance_markdown(
        [(entry.get("title"), entry.get("content")) for entry in entries]
    )


# ── Guidance entry-list tools ────────────────────────────────────────────────
#
# Both receive ``store.get_project_guidance()`` shape — ``{guidance_id,
# rendered_path, entries: [{id, title, content, enabled, author_kind,
# author_role, tags, ...}, ...]}`` (``guidance.propose`` returns the same
# refreshed dict). ``get_guidance`` is a read, so it surfaces the entries the
# agent is fetching; ``propose`` is a write confirm, so it reports only the
# resulting list state, not the entries the caller just supplied.


def _entry_kind(entry: Mapping[str, Any]) -> str:
    # author_kind drives the dashboard split: agent-authored entries are
    # "Lessons", human/system entries are "Project guidance".
    return "lesson" if entry.get("author_kind") == "agent" else "guidance"


def format_guidance_get_guidance(result: Mapping[str, Any]) -> str:
    """Audience: both. ``guidance.get_guidance`` / ``GET /project-guidance`` — the
    project-guidance entries dict (see ``format_project_guidance``).

    Every entry in effect, whichever agents its ``only-`` tags serve it to: its
    id, kind, title and tags on one row, its content beneath, four spaces in,
    line for line, an empty line of it as an empty line. It is the read a refine
    starts from — the id is what ``guidance.propose``'s refine loop keys on —
    and the one place a main reads the lessons addressed to other roles.
    Disabled entries list ids only — inlining their content risks an agent
    applying guidance the user declined."""
    entries = list(result.get("entries") or [])
    if not entries:
        return "Project Guidance: no entries."
    lines = ["Project Guidance"]
    disabled_ids: list[str] = []
    for entry in entries:
        if not entry.get("enabled"):
            disabled_ids.append(str(entry.get("id") or "-"))
            continue
        kind = _entry_kind(entry)
        # tags=lesson beside [lesson] is the same fact twice.
        tags = [tag for tag in (entry.get("tags") or []) if tag != kind]
        tag_suffix = f" tags={', '.join(tags)}" if tags else ""
        title = one_line(entry.get("title"))
        title_text = f" {title}" if title else ""
        lines.append(f"- {entry.get('id') or '-'} [{kind}]{title_text}{tag_suffix}")
        content = str(entry.get("content") or "").strip().splitlines()
        lines.extend(f"    {line}" if line.strip() else "" for line in content)
    if disabled_ids:
        lines.append(f"Not in effect: {', '.join(disabled_ids)}.")
    return "\n".join(lines)


def format_guidance_propose(result: Mapping[str, Any]) -> str:
    """``guidance.propose`` — result of ``store.propose_guidance_entries`` (merge-by-id).

    The result is the refreshed full list (``get_project_guidance`` shape); it does
    not flag which rows this call touched, so the counts below are whole-list. A
    newly-proposed lesson lands disabled (pending the user's approval); listing
    the not-in-effect ids puts the caller's own new id in its hands — the refine
    loop is unusable without one — without claiming every disabled row is its
    own (the user may have disabled others).

    A domain guard's refusal arrives as ``{ok: false, errors: [{message}]}``
    instead; tool id, no tense, since nothing was written on that branch.
    """
    if not result.get("ok", True):
        return error_block("guidance.propose rejected", result.get("errors"))
    entries = list(result.get("entries") or [])
    disabled_ids = [
        str(entry.get("id") or "-") for entry in entries if not entry.get("enabled")
    ]
    total = len(entries)
    head = f"Guidance proposed: {total} entr{'y' if total == 1 else 'ies'} in the list"
    if disabled_ids:
        return (
            f"{head}, {len(disabled_ids)} not yet in effect "
            f"(disabled or pending approval): {', '.join(disabled_ids)}."
        )
    return f"{head}."
