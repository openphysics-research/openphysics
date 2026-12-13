"""Tiered assembly for the agent-facing ``workflow.get_status`` render.

A deterministic headline assembled from act-now facts, blocks ordered
act_now → workload → context → reference (declaration order within a
tier), producer-name headings replaced by action-semantic labels, and the
render-language invariant — a bare number is always a current total;
motion is a marked annotation (``(+2 since your last workflow.get_status)``,
``old → new``, ``[new]``).

Blocks without a styled renderer here fall back to the shared
:func:`..subscriptions.render_subscription` form, so dashboard-profile
blocks (the protocol trio, sessions) keep their existing shape.

Every row is one line: a report row states its verdict from the structured
checklist — how many items are unchecked, and the first unchecked one — and
serves bounded heads of the report's own ``summary`` and ``blocked_on``,
never its body; a row this session already saw serves its identity line
alone. The serve's byte budget sheds whole tiers through
:func:`status_render_tiers` and names what it shed; where only act-now is
left it marks report rows ``short_form`` instead, which shortens their
summary head. No block is cut mid-render and no act-now row is dropped.
"""

from __future__ import annotations

from typing import Any, Mapping

from ..skills.state_subscriptions import subscription_tiers
from .subscriptions import (
    _ABSENCE_LINES,
    _dependency_cycle_lines,
    _dispatch_clause,
    _dispatch_rounds,
    _open_unapproved_line,
    _relay_handoff,
    _report_verdict,
    _settings_delta,
    _workflow_knobs,
    render_subscription,
)
from ._style import one_line
from .workflow import readiness_age_clause


_TIER_RANK = {"act_now": 0, "workload": 1, "context": 2, "reference": 3}
# The two readiness blocks — the summary and the full envelope — share one
# producer and one collapse rule, so they share the edge's act-now promotion.
_READINESS_SUBSCRIPTION_IDS = ("readiness_summary", "readiness")


def status_render_tiers(result: Mapping[str, Any]) -> dict[str, str]:
    """``subscription_id -> the tier this render places its block in``.

    Covers the blocks that render at all: a block the assembly elides costs
    nothing, so the serve's byte budget has nothing to gain by shedding it and
    nothing true to say about it. The tier is the catalog's with the render's
    own promotions applied — an attached instruction lifts its block to
    act-now, and so does a readiness regression, the edge's act-now arm.
    """
    ranks = {rank: tier for tier, rank in _TIER_RANK.items()}
    return {
        sub_id: ranks[rank] for rank, _index, sub_id, _lines in _status_blocks(result)
    }


def _status_blocks(
    result: Mapping[str, Any]
) -> list[tuple[int, int, str, list[str]]]:
    """Every rendering block as ``(tier rank, declaration index, id, lines)``."""
    subscriptions = result.get("subscriptions") or {}
    serve = result.get("serve") if isinstance(result.get("serve"), Mapping) else {}
    tiers = subscription_tiers()

    # One datum, at most one line per serve: above the threshold the
    # curation count renders in its poke form (act-now, instruction
    # attached), so the workload-tier count line stands down.
    pokes_sub = subscriptions.get("pokes")
    curator_poke_active = bool(
        isinstance(pokes_sub, Mapping)
        and ((pokes_sub.get("data") or {}).get("pokes") or {}).get("curator")
    )
    # Same discipline for a knob change on a delta serve: the settings-delta
    # line already carries the changed leaves in the self-identifying
    # old → new form, so the standing knobs block re-renders only on full
    # serves.
    delta_sub = subscriptions.get("settings_delta")
    settings_delta_live = bool(
        serve.get("mode") == "delta"
        and isinstance(delta_sub, Mapping)
        and (delta_sub.get("data") or {}).get("changes")
    )

    # A readiness change edge. Readiness renders on a delta serve only
    # when the failing set moved since this session's last serve, so when its
    # block is present on a delta it *is* the change — a regression rises to
    # act-now because it gates the dispatches that depend on the capability.
    readiness_edge = (
        serve.get("readiness_edge")
        if isinstance(serve.get("readiness_edge"), Mapping)
        else None
    )
    readiness_regressed = bool(readiness_edge and readiness_edge.get("regressed"))

    # The session's opening serve: a row whose next move is a dispatch reads as
    # an ask there, because the user has not spoken to this thread yet.
    session_first_serve = bool(serve.get("session_first_serve"))

    blocks: list[tuple[int, int, str, list[str]]] = []
    for index, sub in enumerate(subscriptions.values()):
        if not isinstance(sub, Mapping):
            continue
        sub_id = str(sub.get("subscription_id") or "")
        if sub.get("status") == "empty" and not sub.get("instructions"):
            continue  # drop-when-empty: skip in the render, keep in the payload
        if sub_id in ("prenode_state", "prenode_queue_summary") and curator_poke_active:
            # One datum, one line: the active curator poke already carries the
            # prenode pile; a second and third vocabulary for it stand down.
            continue
        if sub_id == "workflow_knobs" and settings_delta_live:
            continue
        if (
            serve.get("mode") == "delta"
            and readiness_edge is not None
            and not readiness_regressed
            and sub_id in _READINESS_SUBSCRIPTION_IDS
        ):
            # A recovery-only edge: the all-clear line is the whole notice, and
            # the failing render would say nothing but the standing failures the
            # session has already been told about. Readiness never nags.
            continue
        # An attached instruction promotes its block to act-now; so does a
        # readiness regression, which is the edge's act-now arm.
        if sub.get("instructions") or (
            readiness_regressed and sub_id in _READINESS_SUBSCRIPTION_IDS
        ):
            tier = "act_now"
        else:
            tier = tiers.get(sub_id, "workload")
        lines = _styled_block_lines(
            sub_id, sub, tier, session_first_serve=session_first_serve
        )
        if not lines:
            continue
        blocks.append((_TIER_RANK.get(tier, 1), index, sub_id, lines))
    blocks.sort(key=lambda item: (item[0], item[1]))
    return blocks


def assemble_status_render(result: Mapping[str, Any]) -> list[str]:
    """The full agent render body (headline + tiered blocks), as lines."""
    subscriptions = result.get("subscriptions") or {}
    serve = result.get("serve") if isinstance(result.get("serve"), Mapping) else {}
    readiness_edge = (
        serve.get("readiness_edge")
        if isinstance(serve.get("readiness_edge"), Mapping)
        else None
    )
    blocks = _status_blocks(result)

    lines: list[str] = []
    edge_lines = _readiness_edge_lines(readiness_edge)
    headline = _headline(
        result, serve, subscriptions, bool(blocks) or bool(edge_lines)
    )
    if headline:
        lines.append(headline)
    if edge_lines:
        if lines:
            lines.append("")
        lines.extend(edge_lines)

    act_now = [b for b in blocks if b[0] == 0]
    rest = [b for b in blocks if b[0] != 0]
    # The relay leads with its own header (the reader has no context yet).
    # Bullet-row act-now blocks group under one "Act now:" header; a block
    # that carries its own header line ("Active targets:", "Composition:")
    # keeps it and renders after the group, still ahead of workload.
    relay = [b for b in act_now if b[2] == "relay_handoff"]
    others = [b for b in act_now if b[2] != "relay_handoff"]
    act_rows = [b for b in others if b[3] and b[3][0].startswith("- ")]
    self_headed = [b for b in others if not (b[3] and b[3][0].startswith("- "))]
    for block in relay:
        lines.append("")
        lines.extend(block[3])
    if act_rows:
        lines.append("")
        lines.append("Act now:")
        for block in act_rows:
            lines.extend(block[3])
    for block in self_headed:
        lines.append("")
        lines.extend(block[3])
    previous_rank = 0
    for rank, _index, _sub_id, block_lines in rest:
        if rank != previous_rank:
            lines.append("")
            previous_rank = rank
        lines.extend(block_lines)
    dropped = [str(sub_id) for sub_id in serve.get("dropped") or [] if sub_id]
    if dropped:
        lines.append("")
        lines.append(
            f"Dropped to fit the reply budget: {', '.join(dropped)}. Not marked "
            "served — your next workflow.get_status offers them again."
        )
    return [line for line in lines if line is not None]


def _headline(
    result: Mapping[str, Any],
    serve: Mapping[str, Any],
    subscriptions: Mapping[str, Any],
    has_content: bool,
) -> str:
    """One to three deterministic sentences from act-now facts. No LLM."""

    def _sub(sub_id: str) -> Mapping[str, Any]:
        sub = subscriptions.get(sub_id)
        return sub if isinstance(sub, Mapping) else {}

    def _data(sub_id: str) -> Mapping[str, Any]:
        data = _sub(sub_id).get("data")
        return data if isinstance(data, Mapping) else {}

    standing_clauses = [
        _standing_clause(entry)
        for entry in serve.get("standing") or []
        if isinstance(entry, Mapping) and entry.get("label")
    ]

    active_targets = serve.get("active_targets")
    quiet = serve.get("mode") == "delta" and not has_content
    if quiet:
        # The quiet case says so explicitly — an unexplained near-empty
        # render reads as a broken tool result.
        parts = ["Nothing changed since your last workflow.get_status."]
        if active_targets:
            parts.append(f"{active_targets}.")
        parts.extend(standing_clauses)
        return " ".join(parts)

    clauses: list[str] = []
    # A targeted row's clause counts *targets*, so a targetless report (a Scout
    # survey, an Analyst dispatch) cannot ride in it — it has no target to
    # count, and the action that retires it is its own (comm.dismiss_report).
    # The two slices' targetless rows are counted together in one clause.
    all_blocker_rows = _data("recent_blockers").get("recent_blockers") or []
    all_incomplete_rows = (
        _data("recent_incomplete_warnings").get("recent_incomplete_warnings") or []
    )
    both_slices = [*all_blocker_rows, *all_incomplete_rows]
    blocker_rows = [row for row in all_blocker_rows if _row_has_target(row)]
    incomplete_rows = [row for row in all_incomplete_rows if _row_has_target(row)]
    targetless = sum(1 for row in both_slices if not _row_has_target(row))
    if blocker_rows:
        count = len(blocker_rows)
        plural = "s need" if count != 1 else " needs"
        clauses.append(f"{count} blocked target{plural} routing")
    if incomplete_rows:
        count = len(incomplete_rows)
        plural = "s await" if count != 1 else " awaits"
        # The headline's clause for incomplete targets.
        clauses.append(f"{count} incomplete target{plural} a decision")
    if targetless:
        clauses.append(f"{targetless} targetless report(s) await dismissal")
    # No curator-poke clause: the POKE row below carries the same sentence, and
    # a count clause whose producing block also renders is a double statement.
    settings_rows = _data("settings_delta").get("changes") or []
    if settings_rows:
        clauses.append("settings changed since your last workflow.get_status")
    composition = _sub("composition_state")
    if composition.get("status") == "available":
        stale = str((composition.get("data") or {}).get("stale_surfaces") or "")
        clauses.append(
            "your composed persona is newer than the one this thread loaded"
            if stale == "persona"
            else "this thread's role set is no longer part of the current staffing"
        )
    if active_targets:
        # Short form (the full clause belongs to the quiet case); the target
        # rows themselves render below.
        clauses.append(str(active_targets).split(":", 1)[0])

    sentences: list[str] = []
    if clauses:
        body = "; ".join(clauses[:4]) + "."
        gap = serve.get("gap")
        if gap:
            body = f"Since your last workflow.get_status ({gap} ago): {body[0].lower() + body[1:]}"
        sentences.append(body)
    # No handoff pointer sentence: the relay block leads with its own header
    # directly below the headline.
    sentences.extend(standing_clauses)
    headline = " ".join(sentences)
    return headline[0].upper() + headline[1:] if headline else ""


def _readiness_edge_lines(edge: Mapping[str, Any] | None) -> list[str]:
    """The one-time readiness change notice.

    Renders on the serve the failing set moved and on no other. A regression
    states what broke and that the dispatches depending on it will fail at the
    point of use; the failing rows themselves come from the readiness block,
    which the same edge un-collapses. A recovery has no rows to show — the
    check has left the failing set — so it is a one-line all-clear.
    """
    if not edge:
        return []
    lines: list[str] = []
    regressed = [item for item in (edge.get("regressed") or []) if isinstance(item, Mapping)]
    if regressed:
        lines.append("Environment changed — these checks are newly failing:")
        for item in regressed:
            was = item.get("was")
            transition = f"{was} → {item.get('status')}" if was else str(item.get("status"))
            lines.append(f"- {item.get('check_id')} [{transition}]")
        lines.append(
            "Work that depends on them will fail at the point of use; "
            "re-check before dispatching against them."
        )
    recovered = [str(item) for item in (edge.get("recovered") or []) if item]
    if recovered:
        lines.append(f"Environment recovered: {', '.join(recovered)} now passing.")
    return lines


def _standing_clause(entry: Mapping[str, Any]) -> str:
    detail = entry.get("detail")
    suffix = f" ({detail})" if detail else ""
    return f"Standing: {entry.get('label')}{suffix}."


# ---- styled per-block renderers -----------------------------------------


def _styled_block_lines(
    sub_id: str,
    sub: Mapping[str, Any],
    tier: str = "workload",
    *,
    session_first_serve: bool = False,
) -> list[str]:
    """Final labelled lines for one block, instructions attached beneath.

    The absence case: an empty block whose instruction fired renders
    its absence datum as the signal line instead of eliding. Depth is
    situational: an unstyled **reference**-tier block collapses to its
    summary line on the agent path — the full form stays one drill-down
    call away, and the dashboard profile's programmatic consumers read the
    payload, not this render.
    """
    instructions = [
        item for item in (sub.get("instructions") or []) if isinstance(item, Mapping)
    ]
    data = sub.get("data") if isinstance(sub.get("data"), Mapping) else {}
    if instructions and sub.get("status") == "empty":
        lines = [f"- {_ABSENCE_LINES.get(sub_id, sub.get('summary') or sub_id)}"]
    else:
        renderer = _STYLED_RENDERERS.get(sub_id)
        if renderer is None:
            if tier == "reference":
                lines = [f"- {sub_id}: {sub.get('summary') or sub.get('status')}"]
            else:
                # Instructions attach below, once — this function is their
                # sole owner on the status path.
                lines = render_subscription(sub, include_instructions=False)
        elif sub_id == "dispatch_state":
            # The one renderer that reads the serve's own context: its rows
            # change on the session's opening serve.
            lines = _dispatch_state_styled(
                data, sub, session_first_serve=session_first_serve
            )
        else:
            lines = renderer(data, sub)
    if not lines and not instructions:
        return []
    for instruction in instructions:
        body = str(instruction.get("body") or "").rstrip()
        lines.extend(f"  {line}" if line else "" for line in body.splitlines())
    return lines


def _delta_annotation(value: Any) -> str:
    """Return the motion marker for a count: ``(+2 since your last workflow.get_status)``."""
    if not isinstance(value, int) or value == 0:
        return ""
    sign = "+" if value > 0 else ""
    return f" ({sign}{value} since your last workflow.get_status)"


def _pokes_styled(data: Mapping[str, Any], _sub: Mapping[str, Any]) -> list[str]:
    pokes = data.get("pokes")
    if not isinstance(pokes, Mapping):
        return []
    lines: list[str] = []
    curator = pokes.get("curator")
    if isinstance(curator, Mapping):
        delta = _delta_annotation(curator.get("delta_since_last_serve"))
        lines.append(
            # The poke's row of what awaits curation
            f"- POKE curator: {curator.get('count')} prenodes await "
            f"curation{delta}."
        )
    cartography = pokes.get("cartography")
    if isinstance(cartography, Mapping):
        lines.append(
            f"- POKE cartography: {cartography.get('count')} stable node(s) "
            "have no cluster assignment."
        )
    stage_drift = pokes.get("stage_drift")
    if isinstance(stage_drift, Mapping):
        handles = stage_drift.get("handles")
        named = (
            ": " + ", ".join(str(handle) for handle in handles)
            if isinstance(handles, (list, tuple)) and handles
            else ""
        )
        lines.append(
            f"- POKE stage drift: {stage_drift.get('count')} Stage(s) behind "
            f"the graph{named}."
        )
    return lines


def _dependency_cycles_styled(
    data: Mapping[str, Any], _sub: Mapping[str, Any]
) -> list[str]:
    """The cycle rows themselves — bullet rows, so they group under "Act now:"
    beside the blocker and poke rows."""
    return _dependency_cycle_lines(data)


def _row_has_target(row: Mapping[str, Any]) -> bool:
    """Whether an Act-now row belongs to a target.

    ``target_id`` is the authority, not the label: ``communications.target_id``
    is ``ON DELETE SET NULL``, so a deleted target leaves the row genuinely
    targetless — the same ``target_id IS NULL`` the dismissal path keys on. A
    row on a live target whose label failed to resolve still belongs to it.
    """
    return isinstance(row, Mapping) and bool(row.get("target_id"))


def _report_row(kind: str, row: Mapping[str, Any]) -> str:
    """A BLOCKED/INCOMPLETE report row: verdict, source, reason, retrieval.

    Degrades with the data: a roundless row drops the round segment — no
    ``r None`` artifacts — and a row this session was already served keeps its
    identity and its retrieval call and drops the reason it re-states.

    A **targetless** row renders no target label, but does carry its report id:
    that id is the only handle on it, and the row's own retirement is addressed
    by id (``comm.dismiss_report``) rather than through a target's lifecycle.
    """
    label = row.get("target_label") or row.get("target_id")
    role_set = row.get("role_set")
    round_number = row.get("round")
    source = f"{role_set} r{round_number}" if round_number is not None else str(role_set)
    line = f"- {kind} {label} — {source}" if label else f"- {kind} — {source}"
    if row.get("unchanged"):
        line += ": unchanged"
    else:
        line += _report_verdict(row)
    # The row closes with one stop of its own. ``blocked_on`` is served
    # unquoted, so a field ending in its author's own full stop would otherwise
    # double it against the row's.
    if line.endswith("."):
        line = line[:-1]
    # The row head already carries target, role_set, and round; the bare tool
    # name is retrieval enough.
    if row.get("target_label") and round_number is not None:
        line += ". Report: comm.get_report."
    elif not _row_has_target(row):
        line += (
            f". Report: comm.get_report `{row.get('id')}`; retire with "
            "comm.dismiss_report once the user has decided."
        )
    else:
        line += "."
    return line


def _recent_blockers_styled(
    data: Mapping[str, Any], _sub: Mapping[str, Any]
) -> list[str]:
    return [
        _report_row("BLOCKED", row)
        for row in data.get("recent_blockers") or []
        if isinstance(row, Mapping)
    ]


def _recent_incomplete_styled(
    data: Mapping[str, Any], _sub: Mapping[str, Any]
) -> list[str]:
    return [
        _report_row("INCOMPLETE", row)
        for row in data.get("recent_incomplete_warnings") or []
        if isinstance(row, Mapping)
    ]


#: Dispatch rows served per render. One row per active target, and the user
#: sets how many targets are active. Held open — every active target renders —
#: with the remainder line kept as the knob.
_DISPATCH_ROW_LIMIT = 1000


def _dispatch_state_styled(
    data: Mapping[str, Any],
    _sub: Mapping[str, Any],
    *,
    session_first_serve: bool = False,
) -> list[str]:
    rows = [
        row for row in (data.get("dispatch_state") or []) if isinstance(row, Mapping)
    ]
    if not rows:
        return []
    lines = ["Active targets:"]
    for row in rows[:_DISPATCH_ROW_LIMIT]:
        reopened = " [reopened]" if row.get("reopened") else ""
        next_text = _dispatch_clause(row, styled=True, session_first_serve=session_first_serve)
        flags = [
            name.replace("_", "-")
            for name in ("incomplete", "awaiting_curation")
            if row.get(name)
        ]
        flag_text = f"; {', '.join(flags)}" if flags else ""
        lines.append(
            f"- {row.get('label') or '?'} [{row.get('state')}]{reopened}: "
            f"{_dispatch_rounds(row)} — {next_text}"
            f"{flag_text}."
        )
        # What the loop still owes the gate, and whether the last round moved
        # it. A round that mints faster than it approves reads positive here.
        progress = _open_unapproved_line(row.get("open_unapproved"))
        if progress:
            lines.append(progress)
        # A refused completion on a finished loop: the action clause above is
        # the loop's next round, which cannot settle the target. The gate's
        # own reason follows the row it applies to.
        refusal = row.get("completion_blocked_reason")
        if refusal:
            lines.append(f"  completion refused: {refusal}")
    remainder = len(rows) - _DISPATCH_ROW_LIMIT
    if remainder > 0:
        # The one agent-side list of the targets is the split Assistant's
        # (target.list_targets), so the hint names the surface every reader of
        # this block has.
        lines.append(f"- (+{remainder} more active targets — see the dashboard.)")
    return lines


def _prenode_state_styled(
    data: Mapping[str, Any], _sub: Mapping[str, Any]
) -> list[str]:
    approved = data.get("approved_pending_curation")
    delta = _delta_annotation(data.get("delta_since_last_serve"))
    if not approved and not delta:
        return []
    plural = "s" if approved != 1 else ""
    # The prenode_state line of what awaits curation
    return [f"Awaiting curation: {approved} prenode{plural}{delta}."]


def _prenode_queue_styled(
    data: Mapping[str, Any], sub: Mapping[str, Any]
) -> list[str]:
    counts = data.get("counts") if isinstance(data.get("counts"), Mapping) else {}
    if not any(counts.get(key) for key in ("ready", "blocked", "open")):
        return []
    return [str(sub.get("summary") or "")]


def _verification_frontier_styled(
    data: Mapping[str, Any], _sub: Mapping[str, Any]
) -> list[str]:
    count = data.get("count")
    if not count:
        return []
    top = "; ".join(str(label) for label in (data.get("top_labels") or [])[:3])
    suffix = f" (top: {top})" if top else ""
    plural = "s" if count != 1 else ""
    return [f"Ready for a Reviewer now: {count} node{plural}{suffix}."]


def _review_blockers_styled(
    data: Mapping[str, Any], _sub: Mapping[str, Any]
) -> list[str]:
    blockers = data.get("review_blocker_count") or 0
    pending = data.get("pending_closure_count") or 0
    if not blockers and not pending:
        return []
    return [
        f"Unreviewed nodes holding back reviewed dependents: {blockers}. "
        f"Reviewed, waiting on upstream trust: {pending}."
    ]


def _flagged_styled(data: Mapping[str, Any], _sub: Mapping[str, Any]) -> list[str]:
    rows = data.get("scoped_flagged") or []
    if not rows:
        return []
    lines = ["Flagged in scope:"]
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        reason = f": {row.get('flag_reason')}" if row.get("flag_reason") else ""
        lines.append(f"- {row.get('label')} [{row.get('status')}]{reason}")
    return lines


def _readiness_styled(data: Mapping[str, Any], _sub: Mapping[str, Any]) -> list[str]:
    """Failing checks only; the all-pass case renders nothing, anywhere.

    Readiness never nags: a host that never enabled a capability hears nothing,
    and call failures reach agents at the point of use. The full envelope stays
    one call away through ``workflow.get_readiness``. A result served past the
    readiness cache's lifetime (``checked_seconds_ago``) says its age in the
    heading.
    """
    checks = data.get("checks") if isinstance(data.get("checks"), list) else None
    if checks is None:
        checks = data.get("issues") if isinstance(data.get("issues"), list) else []
    failing = [
        check
        for check in checks
        if isinstance(check, Mapping) and check.get("status") not in ("ready", None)
    ]
    if not failing:
        return []
    age = data.get("checked_seconds_ago")
    lines = [
        f"Failing environment checks ({readiness_age_clause(age)}):"
        if isinstance(age, int)
        else "Failing environment checks:"
    ]
    for check in failing:
        message = f" — {check.get('message')}" if check.get("message") else ""
        lines.append(
            f"- {check.get('id')} [{check.get('status')}/{check.get('severity')}]"
            f"{message}"
        )
    return lines


def _project_description_styled(
    data: Mapping[str, Any], _sub: Mapping[str, Any]
) -> list[str]:
    lines: list[str] = []
    if data.get("research_question"):
        lines.append(f"Project: {data.get('research_question')}")
    lines.extend(_conventions_styled(data, _sub))
    return lines


def _conventions_styled(
    data: Mapping[str, Any], _sub: Mapping[str, Any]
) -> list[str]:
    """The conventions line, shared by the project block and the conventions block."""
    conventions = data.get("conventions")
    if not conventions:
        return []
    if isinstance(conventions, (list, tuple)):
        conventions = "; ".join(str(item) for item in conventions)
    return [f"Conventions: {conventions}"]


def _project_guidance_styled(
    data: Mapping[str, Any], _sub: Mapping[str, Any]
) -> list[str]:
    """The lessons served to the caller, whole.

    A title stands on its own line, two spaces in, and the content beneath it,
    four spaces in, line for line, an empty line of it as an empty line; an
    entry with no title begins with the first line of its content, two spaces
    in. The heading says when the list replaces the one the session was shown
    before, and a session whose every lesson was withdrawn reads one line.
    """
    if data.get("withdrawn"):
        return ["Project guidance: none in effect now."]
    entries = [entry for entry in data.get("entries") or [] if isinstance(entry, Mapping)]
    if not entries:
        return []
    count = len(entries)
    plural = "s" if count != 1 else ""
    if data.get("replaces_earlier"):
        heading = f"Project guidance, replacing the earlier list: {count} lesson{plural}."
    else:
        heading = f"Project guidance: {count} lesson{plural}."
    lines = [heading]
    for entry in entries:
        title = one_line(entry.get("title"))
        content = str(entry.get("content") or "").strip().splitlines()
        if title:
            lines.append(f"  {title}")
        elif content:
            lines.append(f"  {content.pop(0)}")
        lines.extend(f"    {line}" if line.strip() else "" for line in content)
    return lines


def _workflow_knobs_styled(
    data: Mapping[str, Any], _sub: Mapping[str, Any]
) -> list[str]:
    rendered = _workflow_knobs(data)
    return [f"Workflow knobs: {rendered[0]}."] if rendered else []


def _settings_delta_styled(
    data: Mapping[str, Any], _sub: Mapping[str, Any]
) -> list[str]:
    rendered = _settings_delta(data)
    return [f"Settings changed: {rendered[0]}."] if rendered else []


def _relay_styled(data: Mapping[str, Any], sub: Mapping[str, Any]) -> list[str]:
    lines = [str(sub.get("summary") or "")]
    lines.extend(f"  {line}" for line in _relay_handoff(data))
    return [line for line in lines if line]


def _composition_state_styled(
    data: Mapping[str, Any], sub: Mapping[str, Any]
) -> list[str]:
    summary = str(sub.get("summary") or "")
    return [summary] if summary else []


def _system_use_styled(_data: Mapping[str, Any], sub: Mapping[str, Any]) -> list[str]:
    """The last-use block is its producer's one sentence; the attached
    instructions render beneath it. The catalog id is a selector, not content."""
    summary = str(sub.get("summary") or "").strip()
    return [f"- {summary}"] if summary else []


def _headline_only(_data: Mapping[str, Any], _sub: Mapping[str, Any]) -> list[str]:
    """Blocks that feed the headline render no block line of their own."""
    return []


_STYLED_RENDERERS = {
    "pokes": _pokes_styled,
    "dependency_cycles": _dependency_cycles_styled,
    "recent_blockers": _recent_blockers_styled,
    "recent_incomplete_warnings": _recent_incomplete_styled,
    "dispatch_state": _dispatch_state_styled,
    "prenode_state": _prenode_state_styled,
    "prenode_queue_summary": _prenode_queue_styled,
    "verification_frontier_summary": _verification_frontier_styled,
    "review_blockers_summary": _review_blockers_styled,
    "flagged_summary": _flagged_styled,
    "flagged": _flagged_styled,
    "readiness_summary": _readiness_styled,
    "readiness": _readiness_styled,
    "project_description": _project_description_styled,
    "conventions": _conventions_styled,
    "project_guidance": _project_guidance_styled,
    "workflow_knobs": _workflow_knobs_styled,
    "settings_delta": _settings_delta_styled,
    "relay_handoff": _relay_styled,
    "composition_state": _composition_state_styled,
    "system_use": _system_use_styled,
    "recent_changes_summary": _headline_only,
}
