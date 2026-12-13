"""Render operational-state subscription results for the agent-facing surface.

A **subscription result** is the producer dict
(``{subscription_id, status, summary, data, warnings}``) assembled by
``BackendService._produce_subscription`` — it always carries both a one-line
``summary`` and the structured ``data``. A **rendered subscription** is this
module's output, in one of two **forms** selected by the id suffix:

- an id ending in ``_summary`` renders in **summary form** — the ``summary``
  line plus an explicit overflow hint when a display-capped list hides entries;
- a bare id renders in **full form** — the ``data`` payload itself, with
  agent-written body fields served as bounded heads (``… (+N chars)`` names
  what stayed behind the block's retrieval call).

Producers compute both fields unconditionally; the suffix on the id is the sole
declaration of which form an agent receives. Both forms are reached through
:func:`render_subscription`; the two consumers are ``comm.get_brief`` (the
dispatched subagent's startup bundle) and ``workflow.get_status`` (the
role-driven dashboard).
"""

from __future__ import annotations

from typing import Any, Callable, Mapping

from ..project import DEFAULT_CONFIG
from ..skills.state_subscriptions import get_operational_state_subscription_catalog
from ..store.changelog import CONTENT_HEAD_CHARS, bounded_body_length, is_bounded_body
from ._style import head_with_remainder

#: Producer statuses that mark a block as degraded; the marker is the only
#: place summary form carries ``status``, so a warning block and an ok one
#: stay distinguishable.
_PROBLEM_STATUSES = frozenset({"warning", "degraded", "blocking", "error", "failed"})

#: Full-form blocks whose own policy is to render nothing when their data
#: filters to nothing (readiness: "the all-pass case renders nothing,
#: anywhere" — the drill-down stays one ``workflow.get_readiness`` call away).
_SILENT_WHEN_NO_DATA = frozenset({"readiness", "project_guidance"})


def render_subscription(
    sub: Mapping[str, Any], *, include_instructions: bool = True
) -> list[str]:
    """Render one subscription result to indented lines.

    Summary form renders the producer's ``summary`` sentence alone (the
    catalog id is an internal selector, not agent content), with a
    ``[status]`` marker when the producer reported a problem status and an
    overflow hint when a display-capped list hides entries. Full form keeps
    the id heading (it delimits the block) above the ``data`` lines. Empty
    when the result is not a mapping.

    A result carrying serve-time ``instructions`` renders each instruction
    body under the block (the imperative rides its
    signal). An **empty** block with instructions renders its absence datum
    instead of its data — the one case that overrides drop-when-empty, because
    the instruction is unactionable without the absence statement.
    ``include_instructions=False`` leaves instructions (and the absence case)
    entirely to the caller — the styled status path attaches them itself, and
    a double render must have exactly one owner.
    """
    if not isinstance(sub, Mapping):
        return []
    sub_id = str(sub.get("subscription_id") or "")
    summary = str(sub.get("summary") or sub.get("status") or "")
    status = str(sub.get("status") or "")
    marker = f" [{status}]" if status in _PROBLEM_STATUSES else ""
    instructions = (
        [item for item in (sub.get("instructions") or []) if isinstance(item, Mapping)]
        if include_instructions
        else []
    )
    if instructions and sub.get("status") == "empty":
        lines = [f"- {_ABSENCE_LINES.get(sub_id, summary)}"]
    elif sub_id.endswith("_summary"):
        lines = [f"- {summary}{marker}{_overflow_hint(sub)}"]
    else:
        # Full form: the summary line as a heading, then the data beneath.
        data = sub.get("data")
        data_lines = (
            _full_data_lines(sub_id, data) if isinstance(data, Mapping) else []
        )
        if not data_lines and sub_id in _SILENT_WHEN_NO_DATA and not instructions:
            return []
        lines = [f"- {sub_id}: {summary}{marker}"]
        lines.extend(f"    {line}" for line in data_lines)
    for instruction in instructions:
        body = str(instruction.get("body") or "").rstrip()
        lines.extend(f"  {line}" if line else "" for line in body.splitlines())
    return lines


# Absence datums render as the block's line when an attached
# instruction fires on an empty block. The producer owns the datum wording.
_ABSENCE_LINES: dict[str, str] = {
    "dispatch_state": "No active target.",
}


def _budget_note(sub_id: str, lines: list[str]) -> list[str]:
    """A trailing over-budget note when the rendered output exceeds the budget.

    Authoring-surface only: the formatter gallery appends this to its renders so
    authors see which sources need tightening. Live agent renders never carry it
    — its audience never reads a live response, and it fires exactly when the
    render is already too large.

    The ``output_budget`` is a soft, warn-don't-truncate cap: summary forms
    self-cap by item count and rarely trip it; full forms (which have no item cap)
    are the realistic triggers. Renders nothing when within budget or for an id
    absent from the catalog.
    """
    budget = _output_budget(sub_id)
    if budget is None:
        return []
    rendered_len = sum(len(line) for line in lines) + len(lines)  # +newlines
    if rendered_len <= budget:
        return []
    return [f"    (over output_budget: {rendered_len} > {budget} chars)"]


def _output_budget(sub_id: str) -> int | None:
    entry = get_operational_state_subscription_catalog().get(sub_id)
    return entry.output_budget if entry is not None else None


def _overflow_hint(sub: Mapping[str, Any]) -> str:
    """`` (+N more)`` when a summary-form list is display-capped below its count.

    Only subscriptions whose capped list and total count cover the SAME set get a
    hint. ``flagged_summary`` is excluded: its count is unscoped while the list is
    scoped, so a remainder would not mean the shown list is capped (its summary
    line already states both the scoped and total counts).
    """
    data = sub.get("data")
    if not isinstance(data, Mapping):
        return ""
    list_key, total = {
        "verification_frontier_summary": ("top_labels", data.get("count")),
        "review_blockers_summary": ("review_blockers", data.get("review_blocker_count")),
    }.get(str(sub.get("subscription_id")), (None, None))
    shown = data.get(list_key) if list_key else None
    if isinstance(shown, list) and isinstance(total, int):
        extra = total - len(shown)
        if extra > 0:
            return f" (+{extra} more)"
    return ""


def _full_data_lines(sub_id: str, data: Mapping[str, Any]) -> list[str]:
    """Full-form data rendering, dispatched per subscription id.

    Each branch surfaces the actionable content of that producer's ``data`` as
    compact labelled lines. Unknown ids fall back to a minimal key listing so a
    newly-added full-form subscription is never silently blank.
    """
    renderer = _FULL_RENDERERS.get(sub_id)
    if renderer is not None:
        return renderer(data)
    return _default_data_lines(data)


def _project_guidance(data: Mapping[str, Any]) -> list[str]:
    # No enabled entries: no lines, and the block itself stays silent
    # (``_SILENT_WHEN_NO_DATA``).
    content = str(data.get("content") or "").rstrip()
    return content.splitlines() if content else []


def _target_state(data: Mapping[str, Any]) -> list[str]:
    rows = data.get("targets") or []
    if not rows:
        return ["(no targets supplied)"]
    lines: list[str] = []
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        target = row.get("target")
        if not row.get("exists"):
            lines.append(f"- {target}: not found")
            continue
        if row.get("kind") == "target":
            lines.append(
                f"- {row.get('label') or target} [target: {row.get('state')}, "
                f"revision {row.get('revision')}]"
            )
            continue
        if row.get("kind") == "draft_handle":
            lines.append(
                f"- {row.get('draft_handle') or target} [draft:{row.get('resolution_state')}]"
                + (f" → {', '.join(row.get('target_labels') or [])}" if row.get("target_labels") else "")
            )
        else:
            flag = f" FLAGGED: {row.get('flag_reason')}" if row.get("flagged") else ""
            review = f", {row.get('review_state')}" if row.get("review_state") else ""
            lines.append(f"- {row.get('label') or target} [{row.get('status')}{review}]{flag}")
    return lines


def _flagged(data: Mapping[str, Any]) -> list[str]:
    rows = data.get("scoped_flagged") or []
    if not rows:
        return ["(no flagged nodes in scope)"]
    lines: list[str] = []
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        reason = f": {row.get('flag_reason')}" if row.get("flag_reason") else ""
        lines.append(f"- {row.get('label')} [{row.get('status')}]{reason}")
    return lines


def render_staff_roster_lines(data: Mapping[str, Any]) -> list[str]:
    """Render the staff-roster ``data`` to compact labelled lines.

    Shared by the ``staff_roster`` full-form subscription and the
    ``workflow.get_staff_roster`` read tool so both surfaces print one
    roster shape.
    """
    members = data.get("staff") or []
    if not members:
        return ["(no dispatchable staff members)"]
    lines: list[str] = []
    for member in members:
        if not isinstance(member, Mapping):
            continue
        me = "/".join(str(v) for v in (member.get("model"), member.get("effort")) if v)
        head = f"- {member.get('key')} ({member.get('kind')})" + (f" {me}" if me else "")
        lines.append(head)
        for role in member.get("roles") or []:
            if isinstance(role, Mapping) and role.get("delegation_summary"):
                lines.append(f"    {role.get('role')}: {role.get('delegation_summary')}")
    return lines


def _readiness(data: Mapping[str, Any]) -> list[str]:
    """Failing checks only — the one readiness render policy, shared with
    ``status_assembly._readiness_styled``: the all-pass case renders nothing
    (``_SILENT_WHEN_NO_DATA`` drops the block heading too)."""
    checks = data.get("checks") or []
    lines: list[str] = []
    for check in checks:
        if not isinstance(check, Mapping) or check.get("status") in ("ready", None):
            continue
        msg = f" — {check.get('message')}" if check.get("message") else ""
        lines.append(f"- {check.get('id')} [{check.get('status')}/{check.get('severity')}]{msg}")
    return lines


def _prenode_queue(data: Mapping[str, Any]) -> list[str]:
    # The summary heading already states the open/ready/blocked counts.
    lines: list[str] = []
    ready = data.get("ready") or []
    if ready:
        lines.append("ready:")
        for row in ready:
            if isinstance(row, Mapping):
                desc = f" — {row.get('description')}" if row.get("description") else ""
                lines.append(f"  - {row.get('draft_handle')}{desc}")
    blocked = data.get("blocked") or []
    if blocked:
        lines.append("blocked:")
        for row in blocked:
            if isinstance(row, Mapping):
                deps = ", ".join(str(d) for d in (row.get("blocking_draft_dependencies") or []))
                lines.append(f"  - {row.get('draft_handle')}" + (f" (waiting on {deps})" if deps else ""))
    return lines


def _project_description(data: Mapping[str, Any]) -> list[str]:
    lines: list[str] = []
    if data.get("research_question"):
        lines.append(f"research question: {data['research_question']}")
    lines.extend(_conventions(data))
    return lines  # empty -> the heading ("No project description set.") stands alone


def _conventions(data: Mapping[str, Any]) -> list[str]:
    """The conventions line, shared by the project block and the conventions block."""
    if data.get("conventions"):
        return ["conventions: " + "; ".join(str(c) for c in data["conventions"])]
    return []


def _pokes(data: Mapping[str, Any]) -> list[str]:
    pokes = data.get("pokes") or {}
    # Heading carries the count; list only the active pokes' reasons beneath it.
    return [
        f"POKE [{name}]: {poke['reason']}"
        for name, poke in pokes.items()
        if isinstance(poke, Mapping) and poke.get("reason")
    ]


# A report's ``summary`` and ``blocked_on`` are the row's data, and an agent
# writes them at whatever length it likes. A bounded head of each is served;
# the rest of the report — and the tail of an outsized field — stay behind the
# retrieval call. This is also what keeps the act-now tier, which the serve
# budget never sheds, bounded by its row count.
#
# Field heads are knobs held open: each sits far above any prose an agent
# writes, so no field is cut at the serve and the reader is never forced into a
# retrieval round trip by the render itself. The size of a serve is governed by
# comm discipline — how reports are written — not here. The elision-marker
# machinery stays so the knob can be turned back; the tests pin it at small
# settings. The checklist states the verdict positionally; ``blocked_on`` is
# the obstruction itself: the row is act-now precisely because a reader has to
# act on it.
#
# Both report-row renders build their segments here: the full form below, and
# the styled status row in ``status_assembly``, which imports this.
_REPORT_SUMMARY_CHARS = 100_000
_REPORT_BLOCKED_ON_CHARS = 100_000
#: The head a row falls back to when the serve's byte budget cannot be met any
#: other way (:func:`degrade_report_rows`, which marks the row) —
#: reachable only once that budget is turned down too.
_REPORT_SUMMARY_SHORT_CHARS = 10_000
#: The first unchecked item, ``{text, checked, reason, blocked}``: a criterion
#: line, and the author's account of why it could not be checked.
_CHECKLIST_TEXT_CHARS = 100_000
_CHECKLIST_REASON_CHARS = 100_000


def _field_head(value: Any, limit: int) -> str:
    """One line of a report field, elision marked so the cut is visible.

    The single-line collapse is :func:`_style.one_line`, which
    :func:`head_with_remainder` composes on.
    """
    return head_with_remainder(str(value or ""), limit)


def _report_verdict(row: Mapping[str, Any]) -> str:
    """The row's data segments, checklist first.

    The checklist is where a report states its verdict positionally: the counts
    and the first unchecked item's own ``reason`` say what is unfinished and
    why, at a fixed place in the row, whoever wrote the report and however they
    ordered their prose. The ``summary`` head follows as orientation.

    A row the serve marked ``short_form`` serves **every** free-text field it
    carries at :data:`_REPORT_SUMMARY_SHORT_CHARS` instead of that field's own
    head. Capping the summary alone left the lever with a hole a single row
    could walk through: ``blocked_on`` and the checklist's text and reason are
    written by the same author under the same open knobs, so a degraded row
    whose obstruction ran to a hundred thousand characters still cost a hundred
    thousand characters. One head for the whole row is what makes "degraded"
    mean a bounded row.
    """
    short = _REPORT_SUMMARY_SHORT_CHARS if row.get("short_form") else None
    segments: list[str] = []
    total = row.get("checklist_total")
    if isinstance(total, int) and total > 0:
        unchecked = row.get("checklist_unchecked")
        segments.append(
            f"{unchecked if isinstance(unchecked, int) else 0} unchecked of {total}"
        )
    first = row.get("first_unchecked")
    if isinstance(first, Mapping):
        text = _field_head(first.get("text"), short or _CHECKLIST_TEXT_CHARS)
        if text:
            segments.append(f'first unchecked: "{text}"')
        reason = _field_head(first.get("reason"), short or _CHECKLIST_REASON_CHARS)
        if reason:
            segments.append(f'reason: "{reason}"')
    summary = _field_head(row.get("summary"), short or _REPORT_SUMMARY_CHARS)
    if summary:
        segments.append(f'summary: "{summary}"')
    blocked_on = _field_head(row.get("blocked_on"), short or _REPORT_BLOCKED_ON_CHARS)
    if blocked_on:
        segments.append(f"blocked on: {blocked_on}")
    return f": {'; '.join(segments)}" if segments else ""


def _report_rows(rows: Any) -> list[str]:
    """Full-form report rows: the source identity, then the verdict segments.

    The segments are :func:`_report_verdict`'s, so a blocker reads the same
    here as it does on the status row — the two forms differ in what surrounds
    the report (a target label and a retrieval call there, the block heading
    here), not in what the report itself is allowed to spend.

    A row marked ``omitted`` (:func:`shed_report_rows`, reached only when a
    render's byte budget survives neither its other tiers nor row degradation)
    renders as part of a trailing count rather than as a row. The count is
    stated because a block that silently listed fewer rows than it counted
    would read as the whole set.
    """
    lines: list[str] = []
    omitted = 0
    for row in rows or []:
        if not isinstance(row, Mapping):
            continue
        if row.get("omitted"):
            omitted += 1
            continue
        rnd = f" r{row['round']}" if row.get("round") is not None else ""
        source = f"- {row.get('role_set') or '?'}{rnd}"
        # A row with neither a checklist nor a summary still names its source;
        # the datum marks itself absent rather than leaving a bare identity.
        lines.append(source + (_report_verdict(row) or ": (no summary)"))
    if omitted:
        lines.append(f"- (+{omitted} older, not shown.)")
    return lines


def _recent_blockers(data: Mapping[str, Any]) -> list[str]:
    # Empty -> the heading ("No recent blockers.") stands alone; else list the rows.
    return _report_rows(data.get("recent_blockers"))


def _recent_incomplete_warnings(data: Mapping[str, Any]) -> list[str]:
    return _report_rows(data.get("recent_incomplete_warnings"))


#: Report-row blocks, ``subscription_id -> the key its rows sit under``. The
#: two renderers above read exactly these keys; the degradation lever below and
#: the serve cursor read the same map, so a third block joins in one place.
REPORT_ROW_BLOCKS: dict[str, str] = {
    "recent_blockers": "recent_blockers",
    "recent_incomplete_warnings": "recent_incomplete_warnings",
}


def _report_rows_oldest_first(subscriptions: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Every act-now report row across the blocks, oldest first.

    Rows arrive newest-first, and a row's position from the end of its block
    orders it when it carries no timestamp — so both levers below spend the
    oldest rows first and leave the freshest blocker whole longest.
    """
    entries: list[tuple[str, int, dict[str, Any]]] = []
    for block_id, rows_key in REPORT_ROW_BLOCKS.items():
        block = subscriptions.get(block_id)
        if not isinstance(block, Mapping):
            continue
        rows = (block.get("data") or {}).get(rows_key) or []
        for position, row in enumerate(rows):
            if isinstance(row, dict):
                entries.append((str(row.get("created_at") or ""), -position, row))
    entries.sort(key=lambda entry: entry[:2])
    return [row for _created_at, _position, row in entries]


def degrade_report_rows(
    subscriptions: Mapping[str, Any], over_budget: Callable[[], bool]
) -> bool:
    """Mark act-now report rows short-form, oldest first, until they fit.

    A degraded row keeps everything that makes it actionable — its identity,
    its checklist verdict, its obstruction, its retrieval call — and serves the
    ``summary`` at :data:`_REPORT_SUMMARY_SHORT_CHARS` instead of the full one,
    so what a crowded render gives up is orientation depth on reports it has
    already named, not a report. The head's own ``… (+N chars)`` marker names
    what stayed behind ``comm.get_report``.

    Oldest first, so the freshest blocker is the last to lose depth: rows
    arrive newest-first, and a row's position from the end of its block orders
    it when it carries no timestamp.

    Both size-guarded renders reach for this lever once their own tier is
    spent: ``workflow.get_status`` after shedding whole tiers, ``comm.get_brief``
    after routing the worklist's judgment bodies out. Returns whether any row
    was marked, so a caller knows whether to re-render.
    """
    marked = False
    for row in _report_rows_oldest_first(subscriptions):
        # A row this session already saw is one identity line and has no depth
        # to give; a row with no depth left has nothing to shorten.
        if row.get("unchanged") or row.get("short_form"):
            continue
        if not (
            row.get("summary") or row.get("blocked_on") or row.get("first_unchecked")
        ):
            continue
        row["short_form"] = True
        marked = True
        if not over_budget():
            return marked
    return marked


def shed_report_rows(
    subscriptions: Mapping[str, Any], over_budget: Callable[[], bool]
) -> bool:
    """Mark act-now report rows omitted, oldest first, until they fit.

    The lever below degradation, and the last one there is: a degraded row is
    bounded but not free, so a serve carrying enough of them still overruns a
    budget with every row already short. Rows leave oldest first and the block
    states how many are not shown (:func:`_report_rows`).

    **Not reached from** ``workflow.get_status``, whose act-now tier is the
    signal the serve exists to deliver and is never shed — its budget sits far
    above any serve a project produces, and its rows' depth is the whole of
    what it gives up. ``comm.get_brief``'s budget is a harness inline cap two
    orders of magnitude smaller, and the alternative there is not a longer
    render but a truncated one: past the cap the brief's own objective and
    checklist go too. So the brief sheds context rather than losing the
    document. Returns whether any row was marked.
    """
    marked = False
    for row in _report_rows_oldest_first(subscriptions):
        if row.get("omitted"):
            continue
        # An `unchanged` row is one this session already saw, marked by the
        # serve cursor — a path this lever is not reached from today. Skipped
        # anyway, so the lever is correct by construction rather than by a
        # caller's invariant: such a row is already one identity line, and
        # shedding it would spend a row that costs almost nothing.
        if row.get("unchanged"):
            continue
        row["omitted"] = True
        marked = True
        if not over_budget():
            return marked
    return marked


def _dependency_cycle_lines(data: Mapping[str, Any]) -> list[str]:
    """One row per standing cycle, the path as the row.

    The path already closes on the label it opened with, so the row reads as the
    loop it is. Shared by the full form and the styled status row, which differ
    in what surrounds the block, not in what a cycle is called.
    """
    lines: list[str] = []
    for entry in data.get("cycles") or []:
        if not isinstance(entry, Mapping):
            continue
        path = [str(label) for label in entry.get("path") or []]
        if path:
            lines.append(f"- Dependency cycle: {' -> '.join(path)}")
    return lines


def _open_unapproved_line(datum: Any) -> str | None:
    """The loop's progress line: how many open prenodes the completion gate
    still refuses on, and the net change the latest closed Critic round made.

    Motion is a marked annotation, so a stalled loop reads ``(0 since r7)``
    rather than going quiet. Silent only when the loop owes nothing and nothing
    moved.
    """
    if not isinstance(datum, Mapping):
        return None
    count = datum.get("count")
    if not isinstance(count, int):
        return None
    delta = datum.get("delta")
    since = datum.get("since_round")
    if not count and not delta:
        return None
    motion = ""
    if isinstance(delta, int) and isinstance(since, int):
        motion = f" ({'+' if delta > 0 else ''}{delta} since r{since})"
    return f"  open unapproved: {count}{motion}"


def _dispatch_rounds(row: Mapping[str, Any]) -> str:
    """A dispatch row's round clause: the author's and the Critic's latest
    rounds, or, for a loop whose author has no Critic, the author's alone."""
    author = f"author r{row.get('latest_author_round', 0)}"
    if row.get("no_critic"):
        return f"{author}, no critic"
    return f"{author} / critic r{row.get('latest_critic_round', 0)}"


def _completes_by_tail(row: Mapping[str, Any]) -> str:
    """The clause a row's next action takes where the target would settle as
    its record stands (the row's ``completes_by``): the tool's, the user's
    where the tool would refuse an agent, else nothing."""
    completes_by = row.get("completes_by")
    if completes_by == "target.complete":
        return ", or complete the target"
    if completes_by == "target.accept_incomplete":
        return ", or accept the remainder"
    if completes_by == "user":
        # The row's tail where the user completes the target.
        return ", or ask the user to mark it completed"
    return ""


def _restaff_clause(decision: Mapping[str, Any]) -> str:
    keys = decision.get("keys") or ()
    side = decision.get("side")
    if tool := decision.get("required_tool"):
        tools = decision.get("required_tools") or {}
        if len(keys) == 1:
            return f"restaff so that {keys[0]}, which the user allowed, can use {tool}"
        if tools:
            options = [
                f"give '{key}' access to {tools[key]}" if key in tools else f"compose '{key}'"
                for key in keys
            ]
            return "to use an allowed dispatch, " + " or ".join(options)
        member = {"author": "an author", "critic": "a critic"}.get(side, "a staff member")
        clause = f"restaff with {member} that can use {tool}"
        if keys:  # Older actions have one tool for the set of allowed keys.
            clause += f" (the user allowed {', '.join(keys)})"
        return clause
    if len(keys) == 1:
        return f"restaff so that {keys[0]}, which the user allowed, is composed"
    if keys:
        return f"restaff with at least one of the keys the user allowed ({', '.join(keys)})"
    return f"restaff with the {side} the loop awaits"


def _open_briefs_clause(decision: Mapping[str, Any]) -> str:
    ids = decision.get("brief_ids") or ()
    if len(ids) > 1:
        return f"briefs {', '.join(ids)} are open — await their reports or have fresh subagents read them"
    side = decision.get("side")
    prefix = f"{side} " if side else ""
    brief_id = f" {ids[0]}" if ids else ""
    return f"{prefix}brief{brief_id} is open — await its report or have a fresh subagent read it"


def _dispatch_decision_clause(
    row: Mapping[str, Any],
    decision: Mapping[str, Any],
    *,
    styled: bool,
    opening: bool,
) -> str | None:
    state = decision.get("state")
    requests = decision.get("requests") or {}
    waiting_for = decision.get("refusal_id") if state == "blessing" else None
    if state == "restaff":
        clause = _restaff_clause(decision)
    elif state == "blessing":
        key = next((key for key, rid in requests.items() if rid == waiting_for), None)
        if key is not None:
            clause = f"waiting for the user to allow '{key}' (request {waiting_for})"
        elif decision.get("brief_ids"):
            clause = _open_briefs_clause(decision)
        else:
            clause = "two loops meet on this revision — the next brief asks the user to allow it"
    elif state == "open":
        clause = _open_briefs_clause(decision)
    elif state == "dispatch":
        if styled:
            clause = f"next: brief {decision['keys'][0]} r{decision['round']}"
        else:
            clause = f"next: dispatch {decision.get('side')}"
    elif state == "choose":
        round_number = decision.get("round")
        rounds = decision.get("rounds") or {}
        choices = " or ".join(f"{key} r{rounds.get(key, round_number)}" for key in decision["keys"])
        clause = f"next: brief {choices} (a tie: choose one)"
    elif state == "fresh":
        clause = "next: take the user's direction" if opening else "next: dispatch author"
    else:
        return None
    if state in {"restaff", "blessing", "dispatch", "choose"}:
        clause += _completes_by_tail(row)
    if (state == "blessing" and not waiting_for and decision.get("brief_ids")
            and decision.get("can_request_blessing")):
        clause += "; a brief for another review loop asks the user to allow it"
    for key, request_id in requests.items():
        if request_id != waiting_for:
            clause += f"; the user is asked to allow '{key}' (request {request_id})"
    return clause


def _dispatch_clause(
    row: Mapping[str, Any], *, styled: bool = False, session_first_serve: bool = False
) -> str:
    """Render the engine's next action with the row's report flags first."""
    if row.get("blocked"):
        return "blocked — resolve before dispatching"
    decision = row.get("dispatch_action")
    if not isinstance(decision, Mapping):
        decision = {}
    if (styled and row.get("loop_closed")) or decision.get("state") == "settled":
        return "loop closed — nothing to dispatch"

    opening = styled and session_first_serve and row.get("state") == "queued"
    if decision:
        clause = _dispatch_decision_clause(row, decision, styled=styled, opening=opening)
        if clause is not None:
            return clause

    # Compatibility with rows served before dispatch_action.
    awaiting = row.get("awaiting")
    if row.get("mid_dispatch"):
        return f"{awaiting or 'dispatch'} in flight — await its report"
    if styled:
        proposal = row.get("next_dispatch")
        if isinstance(proposal, Mapping):
            return (
                f"next: brief {proposal.get('role_set')} r{proposal.get('round')}"
                f"{_completes_by_tail(row)}"
            )
        if opening:
            return "next: take the user's direction"
        return f"next: dispatch {awaiting or 'author'}"
    if awaiting:
        return f"next: dispatch {awaiting}{_completes_by_tail(row)}"
    return "no dispatch pending"


def _dispatch_state(data: Mapping[str, Any]) -> list[str]:
    lines: list[str] = []
    for entry in data.get("dispatch_state") or []:
        if not isinstance(entry, Mapping):
            continue
        action = _dispatch_clause(entry)
        flags = [
            name
            for name in ("incomplete", "awaiting_curation")
            if entry.get(name)
        ]
        flag_text = f"; {', '.join(f.replace('_', '-') for f in flags)}" if flags else ""
        reopened = " [reopened]" if entry.get("reopened") else ""
        lines.append(
            f"- {entry.get('label') or '?'} [{entry.get('state')}]{reopened}: "
            f"{_dispatch_rounds(entry)}; {action}"
            f"{flag_text}"
        )
        progress = _open_unapproved_line(entry.get("open_unapproved"))
        if progress:
            lines.append(progress)
    return lines


def _prenode_state(_data: Mapping[str, Any]) -> list[str]:
    # The summary heading already states the counts; no extra data line.
    return []


def _delta_since_baseline(data: Mapping[str, Any]) -> list[str]:
    delta = data.get("delta")
    if not isinstance(delta, Mapping):
        return []  # heading ("No recognizable baseline token.") stands alone
    changes = delta.get("changes") or delta.get("changed") or []
    if not changes:
        return ["no changes since baseline"]
    lines: list[str] = []
    for change in changes:
        if isinstance(change, Mapping):
            # Name the changed domain (and previous→current hash when present),
            # not the raw nested payload.
            key = change.get("key") or change.get("kind") or "?"
            lines.append(f"- {key} changed")
        else:
            lines.append(f"- {change}")
    return lines


def _summary_only(_data: Mapping[str, Any]) -> list[str]:
    """For scalar / protocol blocks whose summary heading is the whole content."""
    return []


def _default_data_lines(data: Mapping[str, Any]) -> list[str]:
    """Fallback for a full-form subscription with no dedicated renderer."""
    lines: list[str] = []
    for key, value in data.items():
        if isinstance(value, list):
            lines.append(f"{key}: {', '.join(str(v) for v in value)}" if value else f"{key}: (none)")
        elif isinstance(value, Mapping):
            lines.append(f"{key}: {', '.join(f'{k}={v}' for k, v in value.items())}")
        else:
            lines.append(f"{key}: {value}")
    return lines


#: Relay-handoff render knobs, held open like the report heads: the handoff
#: inlines a previous thread's own writing on the act-now tier and is served
#: whole. The item limits and heads stay as the knob; ``comm.get_latest_relay``
#: remains the full read.
_RELAY_SUMMARY_CHARS = 100_000
_RELAY_NEXT_ACTIONS = 1000
_RELAY_NEXT_ACTION_CHARS = 100_000
_RELAY_BLOCKERS = 1000
_RELAY_BLOCKER_CHARS = 100_000


def _relay_items(items: Any, keep: int, chars: int) -> list[str]:
    """The kept head of a relay list, each item capped, remainder named."""
    kept = [f"- {head_with_remainder(str(item), chars)}" for item in items[:keep]]
    remainder = len(items) - keep
    if remainder > 0:
        kept.append(f"- (+{remainder} more: comm.get_latest_relay.)")
    return kept


def _relay_handoff(data: Mapping[str, Any]) -> list[str]:
    if data.get("mode") != "handoff":
        return []  # the notice form is fully carried by its summary line
    lines: list[str] = []
    if data.get("summary"):
        lines.append(
            f"Summary: {head_with_remainder(str(data['summary']), _RELAY_SUMMARY_CHARS)}"
        )
    next_actions = data.get("next_actions") or []
    if next_actions:
        lines.append(
            "Next actions (what the user was weighing, in the previous thread's "
            "words. Assess before acting):"
        )
        lines.extend(
            _relay_items(next_actions, _RELAY_NEXT_ACTIONS, _RELAY_NEXT_ACTION_CHARS)
        )
    blockers = data.get("unresolved_blockers") or []
    if blockers:
        lines.append("Unresolved blockers:")
        lines.extend(_relay_items(blockers, _RELAY_BLOCKERS, _RELAY_BLOCKER_CHARS))
    return lines


def _knob_value(value: Any) -> str:
    # One vocabulary: the settings key as-is (the same form settings_delta and
    # setting.set_config use), booleans uniformly on/off. A prose alias per
    # knob made one line carry three naming styles.
    if isinstance(value, bool):
        return "on" if value else "off"
    return str(value)


#: Shipped workflow-knob defaults; the knobs block renders deviations only, so
#: a default-configured project reads no knob line at all.
_KNOB_DEFAULTS: Mapping[str, Any] = DEFAULT_CONFIG.get("workflow", {})


def _workflow_knobs(data: Mapping[str, Any]) -> list[str]:
    knobs = data.get("knobs") or {}
    if not isinstance(knobs, Mapping) or not knobs:
        return []
    parts = [
        f"{key} {_knob_value(value)}"
        for key, value in knobs.items()
        # Sentinel default: a knob the shipped config does not know always renders.
        if value != _KNOB_DEFAULTS.get(str(key), object())
    ]
    return ["; ".join(parts)] if parts else []


#: Per-value render knob for an ``old → new`` motion, held open: a change-log
#: value renders whole. A value the store already bounded (a content body)
#: passes through with its marker stating the size of the real body.
_DELTA_VALUE_CHARS = 100_000


def _delta_value(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if value is None:
        return "unset"
    text = str(value)
    if len(text) <= _DELTA_VALUE_CHARS or is_bounded_body(text):
        return text
    return f"{text[:_DELTA_VALUE_CHARS]}… (+{len(text) - _DELTA_VALUE_CHARS} chars)"


def _body_size(value: Any) -> str:
    """A content body's size in characters, read through the store's bound."""
    if value is None:
        return "unset"
    text = str(value)
    length = bounded_body_length(text)
    return f"{length if length is not None else len(text)} chars"


def _content_delta(old: Any, new: Any) -> str | None:
    """A content edit's size motion, ``None`` when both bodies arrive whole.

    A body past the store's bound reaches the render as a head of fixed length,
    and an edit deep in a node's content hands the row that same head twice —
    so the row states what the edit did to the body's size and leaves the text
    to ``graph.get_node`` and the blame view. Bodies short enough to arrive
    whole are the edit itself and render as themselves.
    """
    if all(
        len(str(value)) <= CONTENT_HEAD_CHARS
        for value in (old, new)
        if value is not None
    ):
        return None
    return f"{_body_size(old)}→{_body_size(new)}"


def _settings_delta(data: Mapping[str, Any]) -> list[str]:
    changes = data.get("changes") or []
    parts: list[str] = []
    for change in changes:
        if not isinstance(change, Mapping):
            continue
        path = change.get("path")
        old = change.get("old")
        new = change.get("new")
        # One motion syntax, the render-language invariant: old → new.
        parts.append(f"{path} {_delta_value(old)} → {_delta_value(new)}")
    return ["; ".join(parts)] if parts else []


_FULL_RENDERERS: dict[str, Any] = {
    "project_guidance": _project_guidance,
    "target_state": _target_state,
    "staff_roster": render_staff_roster_lines,
    "flagged": _flagged,
    "readiness": _readiness,
    "prenode_queue": _prenode_queue,
    # Smart-stat curated blocks.
    "project_description": _project_description,
    "conventions": _conventions,
    "pokes": _pokes,
    "dependency_cycles": _dependency_cycle_lines,
    "recent_blockers": _recent_blockers,
    "recent_incomplete_warnings": _recent_incomplete_warnings,
    "dispatch_state": _dispatch_state,
    "prenode_state": _prenode_state,
    "delta_since_baseline": _delta_since_baseline,
# Serve-cursor blocks.
    "relay_handoff": _relay_handoff,
    "workflow_knobs": _workflow_knobs,
    "settings_delta": _settings_delta,
    # Scalar / protocol blocks: the summary heading is the whole content.
    "composition_state": _summary_only,
    "caller_needs_full_snapshot": _summary_only,
    "state_revision_snapshot": _summary_only,
    "recent_sessions": _summary_only,
    "recent_delegation_events": _summary_only,
}
