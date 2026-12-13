"""Formatters for the ``workflow.*`` tools (dual-use).

All but one are observational reads; ``format_workflow_record_papercut`` is
the write confirm for the papercut log.

``format_workflow_get_status`` / ``_get_readiness`` / ``_get_changes`` are
``Audience: both`` — they consume the same ``Mapping`` the daemon returns
(``.get()`` access, ``json_text`` fallback for a non-mapping), so the headless
``dashboard`` group reuses them directly. The turn/staff-roster formatters are
``Audience: agent``.

``format_workflow_get_status`` renders the role-driven smart-stat dashboard:
act-now signals (pokes, blockers) first, then dispatch / prenode state, the
caller's operational-state subscriptions, and a baseline delta when present.
Empty and threshold-unmet sections are omitted so the agent never reads
default-zero noise. See ``_style`` for the house style.
"""

from __future__ import annotations

from typing import Any, Mapping

from ..mcp._serialize import json_text
from ._style import error_block, warnings_block
from .subscriptions import _content_delta, _delta_value, render_staff_roster_lines


def format_workflow_get_status(result: Any) -> str:
    """Audience: both. ``workflow.get_status`` / ``GET /workflow-status`` — result
    of ``backend.get_workflow_status``.

    The tiered agent render (``status_assembly``): a deterministic headline
    from act-now facts, then blocks ordered act_now → workload → context →
    reference with action-semantic labels. A subscription whose producer
    marked it ``status="empty"`` is dropped from the render — no default-zero
    noise — unless a serve-time instruction attached to it, in which case its
    absence datum renders as the signal line. It stays in the payload's
    ``subscriptions`` map for programmatic/daemon consumers either way. The
    only envelope left is resolution-level ``warnings`` (an unresolvable
    role-set key); each subscription carries its own per-block warnings
    inside its result.
    """
    if not isinstance(result, Mapping):
        return json_text(result)

    from .status_assembly import assemble_status_render

    lines: list[str] = ["Workflow Status"]
    lines.extend(assemble_status_render(result))

    # Resolution-level warnings only; nothing renders when there are none
    # (the module contract: no default-zero noise). The payload's envelope
    # list can carry copies of per-block warnings for programmatic consumers;
    # the render admits only warnings no assembled block already stated.
    body = "\n".join(lines)
    unstated = [w for w in (result.get("warnings") or []) if str(w) not in body]
    warnings = warnings_block(unstated).lstrip("\n")
    if warnings:
        lines.append(warnings)
    # Blank lines are the assembly's tier separators; only leading/trailing
    # noise is dropped.
    return "\n".join(lines).strip()


def readiness_age(seconds: int) -> str:
    """The age of a readiness result as its renders write it: seconds below two
    minutes, minutes below two hours, hours above, each rounded down."""
    if seconds < 120:
        return f"{seconds} s"
    if seconds < 7200:
        return f"{seconds // 60} min"
    return f"{seconds // 3600} h"


def readiness_age_clause(seconds: int) -> str:
    """The clause every agent-facing readiness render writes for a result
    served past the readiness cache's lifetime."""
    return f"checked {readiness_age(seconds)} ago; a re-check has started"


def format_workflow_get_readiness(result: Any) -> str:
    """Audience: both. ``workflow.get_readiness`` / ``GET /readiness`` — result of
    ``backend.readiness()``.

    The on-demand drill-down for the ``readiness`` / ``readiness_summary``
    subscription: the full provider/capability readiness envelope so an agent
    given only the summary at startup can re-pull every check mid-task. Non-ready
    rows are listed with their status and message; passing rows are summarized as
    a count. A result carrying ``checked_seconds_ago`` (one served past the
    readiness cache's lifetime) says how old it is on its third line.
    """
    if not isinstance(result, Mapping):
        return json_text(result)
    checks = result.get("checks") or []
    issues = [c for c in checks if isinstance(c, Mapping) and c.get("status") != "ready"]
    check_count = len(checks)
    lines = [
        f"Readiness — provider {result.get('provider') or '?'}; "
        f"overall {result.get('overall_status') or 'unknown'}",
        f"{check_count} check{'s' if check_count != 1 else ''}, {len(issues)} not ready.",
    ]
    age = result.get("checked_seconds_ago")
    if isinstance(age, int):
        clause = readiness_age_clause(age)
        lines.append(
            f"{clause[:1].upper()}{clause[1:]}. "
            "Call again in about 10 seconds for the current result."
        )
    for check in issues:
        msg = f" — {check['message']}" if check.get("message") else ""
        lines.append(f"  - {check.get('id')} [{check.get('status')}/{check.get('severity')}]{msg}")
        # The drill-down is the one surface that carries the fix steps; the
        # envelope renders stay consequence-only. Remedies are host/settings
        # actions, so the label names the move — raise it to the user — not
        # just the actor, leaving no reading where the agent attempts it.
        if check.get("remedy"):
            lines.append(f"      fix (raise to user): {check['remedy']}")
    actions = result.get("setup_actions") or []
    if actions:
        lines.append("Setup actions: " + ", ".join(str(a.get("id")) for a in actions if isinstance(a, Mapping)))
    return "\n".join(lines)


def format_workflow_get_staff_roster(result: Mapping[str, Any]) -> str:
    """``workflow.get_staff_roster`` — result of ``backend.get_staff_roster()``.

    The on-demand drill-down for the ``staff_roster`` subscription: the
    dispatchable composed staff members (role-set keys, author/critic kind,
    model/effort, per-role delegation summaries) a brief-authoring role keys
    briefs against. Renders the same body the subscription's full form does.
    """
    if not isinstance(result, Mapping):
        return json_text(result)
    lines = [f"Staff Roster — {result.get('summary') or ''}".rstrip()]
    lines.extend(render_staff_roster_lines({"staff": result.get("staff") or []}))
    warning = result.get("warning")
    # The producer mirrors its warning into the summary; one statement renders.
    if warning and str(warning) != str(result.get("summary") or ""):
        lines.append(warnings_block([warning]).lstrip("\n"))
    return "\n".join(line for line in lines if line)


def format_workflow_get_changes(result: Any) -> str:
    """Audience: both. ``workflow.get_changes`` / ``GET /changes`` — result of
    ``backend.get_changes()``.

    The on-demand drill-down for `recent_changes_summary`: the actual change-log
    rows (newest first) the summary only counts. One compact line per change
    (`actor · operation target [field: old→new]`, a content edit's bodies as
    their sizes), with the `counts_by_session` burst hint and the optional
    group-by buckets surfaced as headers.
    """
    if not isinstance(result, Mapping):
        return json_text(result)
    rows = result.get("changes") or []
    # The window renders once in the header (rows arrive newest first); a full
    # ISO stamp on every row is the largest line item in this render.
    stamps = [str(row.get("created_at")) for row in rows if isinstance(row, Mapping) and row.get("created_at")]
    window = f"; {stamps[-1]} – {stamps[0]}" if stamps else ""
    lines = [f"Recent Changes ({len(rows)}{window})"]
    # Above the rows, not below them: the tool-reply bound truncates to the head
    # of the render, and a filter warning that explains an empty count is the one
    # line a large window must not lose.
    warnings = result.get("warnings") or []
    if warnings:
        lines.append(warnings_block(warnings))
        lines.append("")
    groups = result.get("groups")
    if isinstance(groups, list) and groups:
        lines.append(f"Grouped by {result.get('group_by')}:")
        for group in groups:
            if isinstance(group, Mapping):
                # No bullet: bucket summaries must not read as change rows.
                lines.append(f"    {group.get('label')}: {group.get('count')} change(s)")
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        target = (
            row.get("target_label_snapshot")
            or row.get("node_label_snapshot")
            or "?"
        )
        field = ""
        if row.get("field"):
            old, new = row.get("old_value"), row.get("new_value")
            if row["field"] == "verdict" and row.get("operation") == "judge_node":
                # Early v6 rows used the previous-value slot to link a judgment.
                old = None
            if old is None and new is None:
                field = f" [{row['field']}]"
            else:
                # A content edit arrives as two heads of the stored body, which
                # an edit past the head length leaves identical; the row states
                # the sizes and the text stays `graph.get_node`'s to serve.
                motion = _content_delta(old, new) if row["field"] == "content" else None
                if motion is None:
                    motion = f"{_delta_value(old)}→{_delta_value(new)}"
                field = f" [{row['field']}: {motion}]"
        attr = row.get("attribution_status")
        attr_cue = f" ({attr})" if attr and attr != "certain" else ""
        lines.append(
            f"  - {row.get('actor') or '?'}{attr_cue} · "
            f"{row.get('operation')} {target}{field}"
        )
    by_session = result.get("counts_by_session") or {}
    if by_session:
        lines.append(
            "By session: " + ", ".join(f"{sid}={n}" for sid, n in by_session.items())
        )
    return "\n".join(lines).rstrip()


def format_workflow_get_turn_diff(result: Mapping[str, Any]) -> str:
    """``workflow.get_turn_diff`` — result of ``backend.get_turn_diff``."""
    summary = result.get("summary") or {}
    lines = [
        "Turn Diff",
        f"new={summary.get('new', 0)} modified={summary.get('modified', 0)} "
        f"flagged={summary.get('flagged', 0)} status_changes={summary.get('status_changes', 0)}",
    ]
    for label, key in (
        ("Created", "created"),
        ("Modified", "modified"),
        ("Flagged", "flagged"),
        ("Status changes", "status_changes"),
    ):
        entries = result.get(key) or []
        if entries:
            lines.append(f"{label}: {', '.join(_diff_entry(entry) for entry in entries)}")
    edges = result.get("new_edges") or []
    if edges:
        lines.append("New edges: " + "; ".join(_edge_text(edge) for edge in edges))
    if result.get("attribution_status"):
        lines.append(f"Attribution: {result['attribution_status']}")
    return "\n".join(lines)


def _diff_entry(entry: Any) -> str:
    """One turn-diff list item; a status-change mapping carries its motion."""
    if isinstance(entry, Mapping):
        label = str(entry.get("label") or "?")
        old = entry.get("old") or entry.get("old_status")
        new = entry.get("new") or entry.get("new_status")
        if old is not None or new is not None:
            return f"{label} {old}→{new}"
        return label
    return str(entry)


def _edge_text(edge: Any) -> str:
    if isinstance(edge, Mapping):
        deps = edge.get("depends_on")
        if isinstance(deps, (list, tuple)):
            deps = ", ".join(str(d) for d in deps)
        return f"{edge.get('label')} ← {deps}"
    return str(edge)


def format_workflow_get_turn_status(result: Mapping[str, Any]) -> str:
    """``workflow.get_turn_status`` — result of ``backend.get_turn_status``."""
    if not result.get("ok"):
        return error_block("workflow.get_turn_status unavailable", result.get("errors"))
    lines = [
        f"Turn Status — session {result.get('session_id')} ({result.get('provider')})",
        f"Kind: {result.get('session_kind')}; role: {result.get('role_attribution') or '-'}; "
        f"turns: {result.get('total_turns')}",
    ]
    current = result.get("current_turn")
    if current:
        lines.append(
            f"Current turn {current.get('turn_id')} [{current.get('status')}] "
            f"tool calls: {current.get('tool_call_count')}"
        )
    else:
        lines.append("Current turn: -")
    return "\n".join(lines)


def format_workflow_record_papercut(result: Mapping[str, Any]) -> str:
    """``workflow.record_papercut`` — result of ``backend.record_papercut``.

    A write confirm: the row is appended and there is nothing in it the caller
    did not just supply, so the line states the fact and stops. A domain
    guard's refusal arrives as ``{ok: false, errors: [{message}]}`` instead;
    tool id, no tense, since nothing was written on that branch.
    """
    if not result.get("ok", True):
        return error_block("workflow.record_papercut rejected", result.get("errors"))
    return "Papercut recorded."


def format_workflow_get_turn_log(result: Mapping[str, Any]) -> str:
    """``workflow.get_turn_log`` — result of ``backend.get_turn_log``."""
    if not result.get("ok"):
        return error_block("workflow.get_turn_log unavailable", result.get("errors"))
    turns = result.get("turns") or []
    lines = [
        f"Turn Log — session {result.get('session_id')} ({result.get('provider')}); "
        f"{len(turns)} turn{'s' if len(turns) != 1 else ''}"
    ]
    for turn in turns:
        calls = turn.get("tool_calls") or []
        count = len(calls)
        lines.append(
            f"- turn {turn.get('turn_id')} [{turn.get('status')}] "
            f"{count} tool call{'s' if count != 1 else ''}"
        )
        for call in calls:
            lines.append(f"    {call.get('tool_id') or call.get('name')}")
    return "\n".join(lines)
