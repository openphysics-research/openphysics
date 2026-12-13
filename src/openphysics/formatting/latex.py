"""Agent-facing formatters for the ``cap.latex.*`` tools.

``compile_latex`` surfaces the compile outcome — the PDF path on success, or the
categorized log issues (errors, unresolved refs/cites, warnings, bad boxes) —
and points at the ``.log`` wherever the compile left one. ``new_latex_document``
confirms the scaffold. See ``_issue_lines`` for the issue-block house style.
"""

from __future__ import annotations

from typing import Any, Mapping, Sequence

from ._style import error_block

_MAX_ERRORS = 5


def _rejection(result: Mapping[str, Any], tool_id: str) -> str | None:
    """The rejection render for ``{ok: false, errors: [{message}]}``, else ``None``.

    ``compile`` already spends ``ok`` on the compile verdict — a failed compile
    is a completed call whose log is the payload — so a refusal is recognized by
    its top-level ``errors`` list, which no compile result carries (its own
    diagnostics live under ``report``)."""
    if not result.get("ok", True) and isinstance(result.get("errors"), list):
        return error_block(f"{tool_id} rejected", result.get("errors"))
    return None


def _issue_lines(label: str, issues: Sequence[Any]) -> list[str]:
    issues = list(issues)
    if not issues:
        return []
    lines = [f"{label} ({len(issues)}):"]
    for issue in issues:
        if isinstance(issue, Mapping):
            # For an unresolved ref/cite the key is the actionable signal (unless
            # it is the unparsed sentinel); otherwise the human message/note.
            key = issue.get("key")
            if key and key != "<unparsed>":
                detail = key
            else:
                detail = issue.get("message") or issue.get("note") or ""
            if issue.get("line") is not None:
                detail = f"{detail} (line {issue['line']})"
            elif issue.get("page") is not None:
                detail = f"{detail} (page {issue['page']})"
            kind = issue.get("kind")
            prefix = f"[{kind}] " if kind else ""
            lines.append(f"  - {prefix}{detail}".rstrip())
        else:
            lines.append(f"  - {issue}")
    return lines


def format_cap_latex_compile(result: Mapping[str, Any]) -> str:
    """``cap.latex.compile`` — PDF path on success, else categorized log issues."""
    rejected = _rejection(result, "cap.latex.compile")
    if rejected is not None:
        return rejected
    notes = [str(note) for note in (result.get("notes") or [])]

    if result.get("ok"):
        passes = result.get("passes")
        pass_note = f" ({passes} pass{'es' if passes != 1 else ''})" if passes else ""
        # Success gates on errors/unresolved/rerun only — warnings and bad
        # boxes still ride the report. Their entries are bare log lines with no
        # file attribution, so where the compile left the log the reader is
        # pointed at it: that is the only copy that says which file and line a
        # bad box belongs to.
        report = result.get("report") or {}
        warnings = report.get("other_warnings") or []
        bad_boxes = report.get("bad_boxes") or []
        clean_note = " Log clean." if not (warnings or bad_boxes) else ""
        lines = [f"Compiled → {result.get('pdf')}{pass_note}.{clean_note}"]
        lines.extend(_issue_lines("Warnings", warnings))
        lines.extend(_issue_lines("Bad boxes", bad_boxes))
        if result.get("log_path"):
            lines.append(f"Log left at {result['log_path']} for inspection.")
        lines.extend(notes)
        return "\n".join(lines)

    error = result.get("error")
    if error == "engine_not_found":
        return (
            "LaTeX compile failed: no engine found. Set a LaTeX engine in "
            "Settings → Capabilities, or install TeX Live."
        )
    if error == "timeout":
        lines = ["LaTeX compile timed out."]
        if result.get("log_path"):
            lines.append(f"Log left at {result['log_path']} for inspection.")
        return "\n".join([*lines, *notes])

    passes = result.get("passes")
    pass_note = f" ({passes} pass{'es' if passes != 1 else ''})" if passes else ""
    # The pass count rides failures too: "Rerun advised" after the maximum
    # passes with no count would invite a compile cycle that cannot help.
    lines = [f"LaTeX compile failed{pass_note}."]
    if detail := result.get("detail"):
        # Show the capability's own diagnostic sentence.
        lines.append(str(detail))
    report = result.get("report") or {}
    log_path = result.get("log_path")
    if report.get("rerun_advised"):
        lines.append("Rerun advised (labels/refs may be unresolved).")
    errors = report.get("errors") or []
    # A LaTeX error cascades — only the first few carry signal, so cap them and
    # point at the retained log for the rest. Without a retained log the full
    # list is the only copy, so nothing is dropped. Warnings are not truncated.
    if len(errors) > _MAX_ERRORS and log_path:
        dropped = len(errors) - _MAX_ERRORS
        lines.extend(_issue_lines("Errors", errors[:_MAX_ERRORS]))
        lines.append(
            f"  {dropped} additional errors truncated, complete log at {log_path}"
        )
    else:
        lines.extend(_issue_lines("Errors", errors))
    lines.extend(_issue_lines("Unresolved refs/cites", report.get("unresolved") or []))
    lines.extend(_issue_lines("Warnings", report.get("other_warnings") or []))
    lines.extend(_issue_lines("Bad boxes", report.get("bad_boxes") or []))
    lines.extend(notes)
    if log_path:
        lines.append(f"Log left at {log_path} for inspection.")
    return "\n".join(lines)


def format_cap_latex_new_document(result: Mapping[str, Any]) -> str:
    """``cap.latex.new_document`` — confirm the scaffolded paper directory."""
    rejected = _rejection(result, "cap.latex.new_document")
    if rejected is not None:
        return rejected
    # The resolved bibliography path is exactly what the agent needs to write
    # \bibliography{...}; scaffold provenance is not actionable.
    bib = result.get("bibliography")
    bib_text = f"; bibliography at {bib}" if bib else ""
    return f"Scaffolded {result.get('path')}/. Edit {result.get('main')}{bib_text}."
