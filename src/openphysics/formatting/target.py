"""Formatters for the ``target.*`` surface (dual-use — see audience tags).

The write tools (`propose`/`update_target`/`transition`) receive the doc-spec
envelope ``{ok: true, target: {...}}`` on success or ``{ok: false, errors:
[{message}]}`` on a domain failure; `get_target` receives the canonical target
row, and `list_targets` one page of target rows. The daemon target endpoints
return the same envelope/row shapes, so the shared (``both``) formatters serve
the MCP tools and the headless CLI alike. The human-only target paths
(``create``/``active``/``delete``, and ``GET /targets``' ``list``) carry
``human``-tagged formatters here. Target rows
carry ``id, label, type, deliverables, suggested_stages, suggested_nodes,
suggested_artifacts, one_off_instructions, make_plan_if_none_present, state, active, dependencies,
created_at, last_modified_at``. See ``_style`` for the house style.
"""

from __future__ import annotations

from typing import Any, Mapping, Sequence

from ._style import error_block, head_with_remainder


def _target_line(verb: str, target: Mapping[str, Any]) -> str:
    """Identity + system-determined state for a write confirmation.

    Drops the content the caller supplied
    (label/deliverables/suggested_stages); surfaces
    only the durable outcome the agent can't reconstruct — the resulting
    lifecycle state and the dashboard ``active`` flag."""
    return (
        f"{verb} target `{target.get('label')}` [{target.get('state')}] "
        f"active={bool(target.get('active'))}."
    )


def _confirm(result: Mapping[str, Any], verb: str, *, tool: str) -> str:
    if not result.get("ok"):
        # Tool name, no tense: nothing was written on this branch, so the
        # header must not read as a write that happened and was then rejected.
        return error_block(f"{tool} rejected", result.get("errors"))
    return _target_line(verb, result.get("target") or {})


def format_target_propose(result: Mapping[str, Any]) -> str:
    """Audience: both. ``target.propose`` — ``{ok, target}`` (or ``{ok: false, errors}``)."""
    if not result.get("ok"):
        return error_block("target.propose rejected", result.get("errors"))
    # Propose always writes state='draft', active=False — constants carry no
    # information, so the confirm is the identity alone.
    target = result.get("target") or {}
    return f"Proposed target `{target.get('label')}`."


def format_target_update_target(result: Mapping[str, Any]) -> str:
    """Audience: both. ``target.update_target`` — ``{ok, target}`` (or
    ``{ok: false, errors}``). An agent's content edit superseding
    current-revision work stages instead of applying with the effective
    ``workflow.auto_target`` off (``staged_pending_edit``)."""
    target = result.get("target") or {}
    if result.get("ok") and target.get("staged_pending_edit"):
        # Two facts plus the one trap: an agent that re-reads and sees the
        # old content otherwise concludes the write failed and retries.
        return (
            f"Staged your edit to target `{target.get('label')}` for the user's "
            "review — not applied: a re-read shows the pre-edit content until "
            "they accept."
        )
    text = _confirm(result, "Updated", tool="target.update_target")
    if result.get("ok") and target.get("revision_warning"):
        text += f"\n{target['revision_warning']}"
    if result.get("ok") and target.get("demoted_from"):
        # The edit itself caused the state change.
        text += (
            f"\nDemoted {target['demoted_from']} → draft: this edit invalidated "
            "the approval; the target needs re-approval before the next dispatch."
        )
    return text


def format_target_transition(result: Mapping[str, Any]) -> str:
    """Audience: both. ``target.transition`` — ``{ok, target}`` (or ``{ok: false, errors}``).

    No transition bumps the revision, so none carries a ``revision_warning``
    today; the key is still rendered because it rides on the target payload
    generally, and a caller that attaches one gets it shown rather than
    swallowed."""
    if not result.get("ok"):
        return _confirm(result, "Transitioned", tool="target.transition")
    target = result.get("target") or {}
    text = _target_line("Transitioned", target)
    if target.get("revision_warning"):
        text += f"\n{target['revision_warning']}"
    return text


def format_target_accept_incomplete(result: Mapping[str, Any]) -> str:
    """Audience: agent. ``target.accept_incomplete`` — the transition envelope,
    with refusals naming the tool the caller actually invoked."""
    if not result.get("ok"):
        return error_block("target.accept_incomplete rejected", result.get("errors"))
    return format_target_transition(result)


def format_target_complete(result: Mapping[str, Any]) -> str:
    """Audience: agent. ``target.complete`` — the transition envelope, with
    refusals naming the tool the caller actually invoked. The human's
    hand-completion renders through ``format_target_transition``."""
    if not result.get("ok"):
        return error_block("target.complete rejected", result.get("errors"))
    return format_target_transition(result)


def format_target_resume(result: Mapping[str, Any]) -> str:
    """Audience: agent. ``target.resume`` — the transition envelope, with
    refusals naming the tool the caller actually invoked (the setting-gated
    refusal an agent meets with ``workflow.auto_target`` off arrives here). The
    human routes render through ``format_target_transition``."""
    if not result.get("ok"):
        return error_block("target.resume rejected", result.get("errors"))
    return format_target_transition(result)


def format_target_accept_blocked(result: Mapping[str, Any]) -> str:
    """Audience: agent. ``target.accept_blocked`` — the transition envelope,
    with refusals naming the tool the caller actually invoked."""
    if not result.get("ok"):
        return error_block("target.accept_blocked rejected", result.get("errors"))
    return format_target_transition(result)


def format_target_create(result: Mapping[str, Any]) -> str:
    """Audience: human. ``POST /target/create`` — human-only (no agent tool; agents
    propose). ``{ok, target}`` envelope (or ``{ok: false, errors}``)."""
    return _confirm(result, "Created", tool="target.create")


def format_target_pending_edit(result: Mapping[str, Any]) -> str:
    """Audience: human. ``POST /target/{id}/pending-edit`` — accept/reject of a
    staged agent edit. ``{ok, accepted, target}`` (or ``{ok: false, errors}``)."""
    if not result.get("ok"):
        return error_block("pending-edit resolve rejected", result.get("errors"))
    target = result.get("target") or {}
    verb = (
        "Applied pending edit to"
        if result.get("accepted")
        else "Discarded pending edit on"
    )
    text = _target_line(verb, target)
    if target.get("revision_warning"):
        text += f"\n{target['revision_warning']}"
    return text


def format_target_active(result: Mapping[str, Any]) -> str:
    """Audience: human. ``POST /target/{id}/active`` — the dashboard-only active flip."""
    if not result.get("ok"):
        return error_block("set active rejected", result.get("errors"))
    target = result.get("target") or {}
    return f"Target `{target.get('label')}`: active={bool(target.get('active'))}."


def format_target_delete(result: Mapping[str, Any]) -> str:
    """Audience: human. ``POST /target/{id}/delete`` — ``{ok, id, label, deleted}``."""
    if not result.get("ok"):
        return error_block("delete target rejected", result.get("errors"))
    return f"Deleted target `{result.get('label')}`."


def format_target_list(rows: Sequence[Mapping[str, Any]]) -> str:
    """Audience: human. ``GET /targets`` — one line per target (no agent tool)."""
    if not rows:
        return "No targets."
    lines = []
    for row in rows:
        active = "*" if row.get("active") else " "
        lines.append(
            f"{active} `{row.get('label')}`  [{row.get('state')}]  {row.get('type')}"
        )
    return "\n".join(lines)


#: Characters of a target's first deliverable a ``target.list_targets`` row shows.
_LIST_DELIVERABLE_CHARS = 120


def _quoted_query(query: str) -> str:
    """``query`` between single quotes, or between double ones where it holds
    an apostrophe, so the next call an agent copies is one call."""
    return f'"{query}"' if "'" in query else f"'{query}'"


def format_target_list_targets(
    rows: Sequence[Mapping[str, Any]],
    *,
    state: str | None = None,
    active: bool | None = None,
    query: str | None = None,
    total: int | None = None,
    offset: int = 0,
) -> str:
    """Audience: agent. ``target.list_targets`` — one page of target rows.

    The heading names the filters the caller passed, in the order ``state``,
    ``active`` or ``inactive``, ``query``. ``rows`` is one page of a
    ``total``-row list starting at ``offset``; a list that fits one page has
    the heading and its rows alone, a partial page states its span and names
    the call for the next one, and the last page of several, like an offset
    past the end, ends ``End of list``. Every filter rides the next call, so
    following it walks the same list."""
    filters = [str(state)] if state else []
    if active is not None:
        filters.append("active" if active else "inactive")
    if query:
        filters.append(f"query={_quoted_query(query)}")
    heading = "Targets" + (f" ({', '.join(filters)})" if filters else "")
    if total is None:
        total = len(rows)
    if not total:
        return f"{heading}: none."
    if offset > 0 and not rows:
        return f"{heading}: {total} total (label order)\nEnd of list"
    paged = offset > 0 or len(rows) < total
    if paged:
        heading += (
            f": {total} total, showing {offset + 1}–{offset + len(rows)} (label order)"
        )
    lines = [heading]
    for row in rows:
        marks = str(row.get("state"))
        if row.get("active"):
            marks += ", active"
        line = f"- `{row.get('label')}` [{marks}]"
        deliverables = row.get("deliverables") or []
        if deliverables:
            line += f": {head_with_remainder(str(deliverables[0]), _LIST_DELIVERABLE_CHARS)}"
        lines.append(line)
    if paged:
        next_offset = offset + len(rows)
        if next_offset < total:
            arguments = [f"state='{state}'"] if state else []
            if active is not None:
                arguments.append(f"active={active}")
            if query:
                arguments.append(f"query={_quoted_query(query)}")
            arguments.append(f"offset={next_offset}")
            lines.append(f"Next page: target.list_targets({', '.join(arguments)})")
        else:
            lines.append("End of list")
    return "\n".join(lines)


def format_target_get_target(result: Mapping[str, Any]) -> str:
    """Audience: both. ``target.get_target`` / ``GET /target/{id}`` — the canonical row."""
    deliverables = result.get("deliverables") or []
    suggested_stages = result.get("suggested_stages") or []
    deps = result.get("dependencies") or []
    nodes = result.get("suggested_nodes") or []
    artifacts = result.get("suggested_artifacts") or []
    one_off = result.get("one_off_instructions") or []
    lines = [
        f"Target ({result.get('type')}): `{result.get('label')}`",
        f"State: {result.get('state')}; active={bool(result.get('active'))}; "
        f"make_plan_if_none_present={bool(result.get('make_plan_if_none_present'))}",
    ]
    if deliverables:
        lines.append("Deliverables:")
        lines.extend(f"  - {deliverable}" for deliverable in deliverables)
    if suggested_stages:
        lines.append("Suggested Stages:")
        lines.extend(
            f"  {index}. {stage}"
            for index, stage in enumerate(suggested_stages, start=1)
        )
    if deps:
        dep_states = result.get("dependency_states") or {}
        lines.append("Starting this target is gated on completing:")
        for dep in deps:
            # The real state, and an explicit missing case: the store omits
            # labels with no live target, and a gate on a deleted target can
            # never clear — collapsing both to "incomplete" hid that.
            marker = dep_states.get(dep) or "no such target"
            lines.append(f"  - ({marker}) `{dep}`")
    if nodes:
        lines.append("Relevant graph nodes:")
        lines.extend(f"  - `{node}`" for node in nodes)
    if artifacts:
        lines.append("Source references:")
        lines.extend(f"  - `{artifact}`" for artifact in artifacts)
    if one_off:
        lines.append("Additional instructions for this target:")
        lines.extend(f"  - {istr}" for istr in one_off)
    return "\n".join(lines)
