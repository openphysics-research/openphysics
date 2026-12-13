"""Agent-facing formatters for the ``comm.*`` communication tools.

Brief / report / relay rows share the ``communications`` shape ``{id, kind,
target_id, target_label, round, role_set, payload, created_at}`` (the
``payload`` carries the kind-specific body; ``target_label`` is batched on by
``_attach_target_labels`` and is what renders — never the internal id). ``comm.judge_prenode`` returns a judgment record;
``comm.get_judgments`` returns the standing rows over one target's products;
``comm.search`` returns ``{ok, results, count}`` over header rows. Reads surface
the body the agent fetched; writes confirm only the durable record (plus
backend-derived flags), not the body the caller just supplied. See ``_style``.
"""

from __future__ import annotations

import json
from typing import Any, Mapping, Sequence

from ._style import (
    changed_since_list,
    error_block,
    head_with_remainder,
    one_line,
    repair_deleted_dependencies_line,
)
from .subscriptions import (
    degrade_report_rows,
    render_subscription,
    shed_report_rows,
)

# Byte budget for the whole rendered `comm.get_brief` result. Harnesses cap the
# tool-result size they deliver inline; past the cap the entire render — the
# objective and the checklist the report must copy verbatim included — is
# spilled to a file or truncated. The tightest cap is Codex Code Mode's
# 10,000-token cell result, estimated at 4 bytes per token, so 40,000 bytes
# per cell including its envelope. The levers run under it in order, worklist
# first: the prenode block's judgment bodies move behind `graph.get_prenode`
# (see `_open_prenode_lines`) or the Critic worklist drops its `changed since`
# details, and the Author's completion changes move behind `comm.get_judgments`.
# Then the whole-work diff, the file products' diffs, and all but the first
# line of their feedback give way before the file block collapses to a count
# routing the reader to `comm.get_judgments` (`_file_product_lines`).
# Then the startup bundle's act-now report rows lose their depth
# (`degrade_report_rows`, the same marking `workflow.get_status` applies under
# its own budget), and finally those rows are shed oldest-first with the count
# stated (`shed_report_rows`). The brief document is never what gives way.
GET_BRIEF_INLINE_BUDGET_BYTES = 40_000

# How many characters of its summary a `comm.search` row carries. A row is a
# pointer to the report, whose summary `comm.get_report` serves whole; `limit`
# bounds the rows and this bounds each row, so a search at the default limit of
# 50 rows stays inside the inline budget a harness gives one tool result. At
# the cap of 500 rows it does not.
SEARCH_SUMMARY_HEAD_CHARS = 200


def _rejection(result: Mapping[str, Any], tool_id: str) -> str | None:
    """The rejection render for ``{ok: false, errors: [{message}]}``, else ``None``.

    Tool id, no tense: nothing was written on this branch, so the header must
    not read as a write that happened and was then rejected."""
    if isinstance(result, Mapping) and not result.get("ok", True):
        return error_block(f"{tool_id} rejected", result.get("errors"))
    return None


def _row_id(row: Mapping[str, Any], *, include_target: bool = True) -> str:
    parts = [str(row.get("id"))]
    role_set = row.get("role_set")
    if role_set:
        parts.append(str(role_set))
    round_value = row.get("round")
    if round_value is not None:
        parts.append(f"r{round_value}")
    target = row.get("target_label") or row.get("target_id")
    if target and include_target:
        parts.append(f"target=`{target}`")
    return " ".join(parts)


def format_comm_write_brief(
    result: Mapping[str, Any], *, warning: str | None = None
) -> str:
    """``comm.write_brief`` — the upserted brief communication record.

    ``warning`` carries whichever advisories the write raised, already joined
    by the caller onto one line. Four sources reach it: the dispatch-producer
    note when the target was not advanced to ``inflight`` (it was ``draft``,
    ``blocked`` or ``completed``), the inactive-target note when the target is
    outside the user's active set, the tool-grant note when the brief's
    caller-authored text names a tool the dispatched role-set does not hold,
    and the Curator repair note when a Curator's brief names flagged verified
    nodes that neither repair setting opens. The first two reach it only from
    a brief that drives its target's lifecycle.
    Each says reconsider; none of them affects the write, which has already
    landed by the time this renders.
    """
    rejected = _rejection(result, "comm.write_brief")
    if rejected is not None:
        return rejected
    # Write confirm: the orchestrator just supplied the brief body; surface only
    # the durable record id the recipient is dispatched against.
    line = f"Brief written: {_row_id(result)}."
    if warning:
        line += f"\nWARNING: {warning}"
    return line


def format_comm_get_brief(result: Mapping[str, Any] | None) -> str:
    """``comm.get_brief`` — the brief record, or ``{brief, startup}`` when a role is given."""
    if not result:
        return "No brief found."
    brief = result.get("brief") if "brief" in result else result
    startup = result.get("startup") if "brief" in result else None
    brief = brief or {}
    payload = brief.get("payload") or {}
    # No row-id header: the reader is the dispatched subagent, which never
    # addresses the brief (report-writing binds to the active brief); ids stay
    # on the orchestrator-facing confirms.
    lines: list[str] = []
    # An abandoned brief still serves its body — the record of what the failed
    # dispatch was told — but the notice leads, because the only correct action
    # on reading it is to stop.
    if isinstance(result, Mapping) and result.get("abandoned"):
        lines.append(
            "This brief was abandoned — its dispatch was declared failed. Do "
            "not continue this task and do not write a report against it; end "
            "your turn."
        )
    lines.append("Brief:")
    # Every single-line splice below goes through `one_line`. Each is a labelled
    # or bulleted row carrying text the orchestrator or the target's own fields
    # supplied, so a newline in one would read as further rows of the block it
    # sits in. The worklist's judgment bodies and the diffs inside them are the
    # brief's genuinely multi-line material and keep their own treatment.
    if payload.get("objective"):
        lines.append(f"Objective: {one_line(payload['objective'])}")
    deliverables = payload.get("deliverables") or []
    if deliverables:
        lines.append("Deliverables:")
        lines.extend(f"  - {one_line(item)}" for item in deliverables)
    suggested_stages = payload.get("suggested_stages") or []
    if suggested_stages:
        lines.append("Suggested Stages:")
        lines.extend(
            f"  {index}. {one_line(item)}"
            for index, item in enumerate(suggested_stages, start=1)
        )
    one_off = payload.get("one_off_instructions") or []
    if one_off:
        lines.append("Additional instructions for this target:")
        lines.extend(f"  - {one_line(item)}" for item in one_off)
    # The graph surfaces the orchestrator pointed this dispatch at (current node
    # labels or `draft:` handles, FK-checked at comm.write_brief). The dispatched
    # subagent is the only reader of this render, so an unrendered reference is
    # never delivered. Labels carry backticks like every other label the
    # formatters emit.
    graph_references = payload.get("graph_references") or []
    if graph_references:
        lines.append("Graph references to inspect:")
        lines.extend(f"  - `{ref}`" for ref in graph_references)
    # Loop-partner report pointers (backend-filled; an author's brief after a
    # Critic's round carries the Critic's report and, while Critic review is
    # off, its own previous one too). Each rendered line carries the read
    # instruction itself — the subagent acts on it at startup, so no separate
    # fragment repeats it.
    if payload.get("critic_report_id"):
        lines.append(
            "Critic feedback on your prior round: read "
            f"comm.get_report(\"{payload['critic_report_id']}\", full=true) "
            "before resuming."
        )
    if payload.get("prior_report_id"):
        lines.append(
            "Your prior round's report: read "
            f"comm.get_report(\"{payload['prior_report_id']}\", full=true) "
            "before resuming."
        )
    if payload.get("author_report_id"):
        lines.append(
            "The report under review: read "
            f"comm.get_report(\"{payload['author_report_id']}\", full=true) first."
        )
    # Cross-revision continuity, derived at serve (never stored on the row): the
    # first brief of a bumped revision names the superseded revision's closing
    # report, the one artifact that survived the bump carrying the critic's
    # findings.
    superseded_report_id = (
        result.get("superseded_report_id") if isinstance(result, Mapping) else None
    )
    if superseded_report_id:
        lines.append(
            "This target was edited onto a fresh revision. The superseded "
            "revision's closing report carries its findings: read "
            f"comm.get_report(\"{superseded_report_id}\", full=true)."
        )
    # The report checklist the agent fills. When get_brief has resolved the
    # merged set (brief criteria ∪ role baseline), render it as a ready-to-fill
    # skeleton — copy each item into the report's success_criteria/failure_modes,
    # set checked/reason, do not retype. Failure modes are already in report form
    # (`I DID NOT …`). Fall back to the brief's own criteria (legacy/degraded).
    resolved_success = payload.get("resolved_success_criteria")
    resolved_failure = payload.get("resolved_failure_modes")
    if resolved_success is not None or resolved_failure is not None:
        lines.extend(
            _report_checklist_skeleton(resolved_success or [], resolved_failure or [])
        )
    else:
        lines.extend(_criteria_lines("Success criteria", payload.get("success_criteria")))
        lines.extend(_criteria_lines("Failure modes", payload.get("failure_modes")))
    if payload.get("shared_directory"):
        lines.append(f"Shared directory: {one_line(payload['shared_directory'])}")
    if payload.get("record_directory"):
        lines.append(f"Record directory: {one_line(payload['record_directory'])}")
    # A composed calculator--coder author gets a distinct pair per family.
    if payload.get("calc_shared_directory"):
        lines.append(
            f"Calculation shared directory: {one_line(payload['calc_shared_directory'])}"
        )
    if payload.get("calc_record_directory"):
        lines.append(
            f"Calculation record directory: {one_line(payload['calc_record_directory'])}"
        )
    if payload.get("code_shared_directory"):
        lines.append(f"Code shared directory: {one_line(payload['code_shared_directory'])}")
    if payload.get("code_record_directory"):
        lines.append(f"Code record directory: {one_line(payload['code_record_directory'])}")
    # Write-up home for a Writer/Writer-Critic/Editor role-set: the constant
    # project-root `write-up/`. Rendered like the dirs above — the path has to
    # reach the agent that writes there, not just the stored payload.
    if payload.get("write_up_directory"):
        lines.append(f"Write-up directory: {one_line(payload['write_up_directory'])}")
    # The bound target's suggested_nodes as labels plus the read pointer: the
    # dispatch's declared inputs are named here and pulled on demand, so the
    # brief stays a framing document rather than a node dump.
    target_node_labels = (
        result.get("target_node_labels") if isinstance(result, Mapping) else None
    ) or []
    if target_node_labels:
        lines.append(
            "Target nodes (read with `graph.get_nodes`): "
            + ", ".join(target_node_labels)
        )
    # The target's source references — the files, notes, transcripts and
    # external refs it was authored against — named the same way: each as the
    # target records it, and the subagent reads the ones it needs.
    target_source_references = (
        result.get("target_source_references") if isinstance(result, Mapping) else None
    ) or []
    if target_source_references:
        lines.append("Source references (the target's cited material; read what you need):")
        lines.extend(f"  - {one_line(item)}" for item in target_source_references)
    # The target's open prenode set with the standing verdict on each — the
    # review loop's worklist, in the author's and the critic's hands at round
    # start rather than a tool call away.
    open_prenodes = (
        result.get("open_prenodes") if isinstance(result, Mapping) else None
    ) or []
    worklist_judgments = (
        result.get("worklist_judgments") if isinstance(result, Mapping) else None
    ) or {}
    # A Critic gets the product worklist in place of the prenode block: every
    # product of the revision, its live hash, and the standing verdict this
    # Critic has on it.
    critic_products = (
        result.get("critic_products") if isinstance(result, Mapping) else None
    )
    # An Author reads the standing verdict on each file and directory product
    # it wrote, after the prenode block, and the whole-work verdict after that.
    file_products = (
        result.get("file_products") if isinstance(result, Mapping) else None
    ) or []
    target_completion = (
        result.get("target_completion") if isinstance(result, Mapping) else None
    ) or []

    # The blocks that scale with the project rather than with the brief. Held
    # apart from the document so they can be re-rendered under the size guard
    # below without disturbing the brief itself.
    def worklist_at(step: int) -> list[str]:
        if critic_products is not None:
            return _critic_product_lines(critic_products, compact=step >= 1)
        return [
            *_open_prenode_lines(
                open_prenodes, worklist_judgments, oversize=step >= 1
            ),
            *_file_product_lines(
                file_products,
                diffs=step < 3,
                feedback_full=step < 4,
                collapsed=step >= 5,
            ),
            *_target_completion_lines(target_completion, diff=step < 2, detail=step < 1),
        ]

    worklist = worklist_at(0)

    def assemble() -> str:
        return "\n".join([*lines, *worklist, *_startup_lines(startup)])

    text = assemble()
    # Only the worklist's judgment bodies scale with the loop, so they are what
    # gives way first when the whole render would overrun the harness budget.
    # In order: the prenode bodies move behind `graph.get_prenode`; then the
    # whole-work diff; then the file products' diffs; then their feedback to
    # its first line; then the file block to a one-line count routing the
    # reader to `comm.get_judgments`. Each swapped-in block says so at the
    # point the reader would have found what it dropped. A Critic's worklist
    # has one step of its own: the `changed since` details.
    for step in range(1, 6):
        if not _over_inline_budget(text):
            break
        compact = worklist_at(step)
        if compact == worklist:
            continue
        worklist = compact
        text = assemble()
    # The startup bundle scales with the project's act-now surfaces, whose own
    # per-field caps sit far above this budget — one 100k-character report
    # summary overruns it alone, and the brief's checklist is what spills. So
    # the second lever is the act-now rows' own depth, marked exactly as
    # `workflow.get_status` marks it under its budget.
    #
    # Depth is not enough on its own here. The act-now slices carry up to ten
    # rows apiece, and a degraded row is bounded rather than free, so a full
    # inbox of them clears this budget several times over with every row already
    # short. The third lever therefore sheds whole rows, oldest first, and the
    # block says how many are not shown. It exists only on this path: the brief
    # is a dispatched subagent's whole instruction, and past the harness cap the
    # objective and the report checklist are lost with the rest, so context
    # gives way rather than the document.
    if _over_inline_budget(text) and isinstance(startup, Mapping):
        subscriptions = startup.get("subscriptions") or {}
        still_over = lambda: _over_inline_budget(assemble())  # noqa: E731
        if degrade_report_rows(subscriptions, still_over):
            text = assemble()
        if _over_inline_budget(text) and shed_report_rows(subscriptions, still_over):
            text = assemble()
    return text


def _over_inline_budget(text: str) -> bool:
    """Whether ``text`` overruns :data:`GET_BRIEF_INLINE_BUDGET_BYTES`.

    The harness cap binds on the JSON-escaped wire bytes (measured:
    backslash-dense payloads cut ~10% below the ASCII cliff), so the budget is
    compared in that denomination — every backslash, quote and newline counts
    twice.
    """
    return (
        len(json.dumps(text, ensure_ascii=False).encode("utf-8"))
        > GET_BRIEF_INLINE_BUDGET_BYTES
    )


def _startup_lines(startup: Any) -> list[str]:
    """The composed startup bundle's block, rendered from the payload in hand.

    Re-rendered rather than cached, so a row the size guard marks ``short_form``
    is served at its shortened depth without rebuilding the brief around it.
    """
    if not isinstance(startup, Mapping):
        return []
    lines: list[str] = []
    subscriptions = startup.get("subscriptions") or {}
    # Drop-when-empty: a producer-marked ``status="empty"`` subscription is
    # skipped in the render (it stays in the payload). Filter first so the
    # "Startup state:" header appears only when something renders.
    non_empty = [
        sub for sub in subscriptions.values()
        if not (isinstance(sub, Mapping) and sub.get("status") == "empty")
    ]
    if non_empty:
        lines.append("Startup state:")
        for sub in non_empty:
            lines.extend(render_subscription(sub))
    # Post-scoping these are dispatch-assembly diagnostics (a brief target
    # that failed to resolve, a missing composition) — and the block is
    # re-read mid-session, so no "Startup" in the label.
    startup_warnings = startup.get("warnings") or []
    if startup_warnings:
        lines.append("Warnings:")
        lines.extend(f"  - {warning}" for warning in startup_warnings)
    return lines


def _open_prenode_lines(
    records: Sequence[Any],
    judgments: Mapping[str, Sequence[Mapping[str, Any]]],
    *,
    oversize: bool = False,
) -> list[str]:
    """The target's open prenodes, each under the verdict standing against it.

    One entry per prenode — handle and description — with the latest closed-round
    judgment of every critic that has judged it indented beneath: verdict,
    feedback, and the diff when the critic attached one. The author's round
    closes on this set; the critic reads its own worklist,
    :func:`_critic_product_lines`. A prenode whose every standing verdict is
    ``NOISSUE`` calls for no action and is named on one line instead of dumped.
    ``oversize`` — the mode
    ``format_comm_get_brief`` switches to when the full render overruns
    ``GET_BRIEF_INLINE_BUDGET_BYTES`` — additionally drops the feedback/diff
    bodies from the remaining entries, keeping handle, description and verdict;
    the block opens by routing the reader to ``graph.get_prenode``, which
    serves each judgment in full. Empty when the dispatch has no target or the
    target has no open prenodes.
    """
    if not records:
        return []

    def _all_noissue(record: Any) -> bool:
        rows = judgments.get(record.draft_handle) or []
        # A lapsed NOISSUE is not "nothing to act on": the verdict no longer
        # stands at the prenode's current content.
        return not repair_losses.get(record.draft_handle) and bool(rows) and all(
            row["verdict"] == "NOISSUE" and row.get("counts") for row in rows
        )

    repair_losses = {
        record.draft_handle: getattr(record, "repair_deleted_dependencies", ())
        for record in records
    }
    noissue = [record for record in records if _all_noissue(record)]
    active = [record for record in records if not _all_noissue(record)]
    lines = [
        f"Open prenodes on this target ({len(records)}), "
        "whichever round emitted them:"
    ]
    if oversize:
        lines.append(
            "  This worklist is too large to inline in full — read a "
            "prenode's judgments (verdict, feedback, suggested diff) with "
            "`graph.get_prenode`."
        )
    if noissue:
        lines.append(
            "  Judged `NOISSUE` by every critic, nothing to act on: "
            + ", ".join(record.draft_handle for record in noissue)
        )
    for record in active:
        lines.append(f"  - {record.draft_handle}: {one_line(record.description)}")
        removed = repair_losses[record.draft_handle]
        if removed:
            notice = (
                "Repair deletion removed dependencies. Read them with `graph.get_prenode`."
                if oversize
                else repair_deleted_dependencies_line(removed)
            )
            lines.append(f"    {notice}")
        for judgment in judgments.get(record.draft_handle) or []:
            if judgment.get("counts") is False:
                suffix = _changed_since_suffix(judgment) if not oversize else ""
                lines.append(
                    f"    lapsed ({judgment['critic_role_set']} r{judgment['round']}): "
                    f"{judgment['verdict']} — changed since{suffix}"
                )
            else:
                lines.append(
                    f"    latest critic verdict ({judgment['critic_role_set']} "
                    f"r{judgment['round']}): {judgment['verdict']}"
                )
            if oversize:
                continue
            lines.append(f"    feedback: {one_line(judgment['feedback'])}")
            if judgment.get("suggested_diff"):
                lines.append("    suggested diff (independently verify it — do not paste):")
                lines.extend(
                    f"    {line}" if line else ""
                    for line in str(judgment["suggested_diff"]).splitlines()
                )
    return lines


def _file_product_lines(
    products: Sequence[Mapping[str, Any]],
    *,
    diffs: bool = True,
    feedback_full: bool = True,
    collapsed: bool = False,
) -> list[str]:
    """The Author's file and directory products, each under its standing verdict.

    One line per product per critic — ``ref — VERDICT (critic, round N)``, with
    the lapse or the withdrawal named — and the feedback and suggested diff
    inlined beneath, exactly as the prenode block inlines a prenode's. This is
    the Writer's only channel for a verdict on a section: it emits no prenodes,
    and the report no longer carries per-product findings.

    Empty while the ledger names no critic for the target: there is nothing
    standing to report. ``diffs``, ``feedback_full`` and ``collapsed`` are the
    successive compaction steps ``format_comm_get_brief`` applies under the
    inline budget; the collapsed form routes the reader to the tool that serves
    the bodies in full.
    """
    if not products:
        return []
    header = (
        f"Your files ({len(products)}) — the Critic's standing verdict on each, "
        "with its feedback and suggested diff; `comm.get_judgments` serves them "
        "in full when this brief is compacted."
    )
    if collapsed:
        return [
            f"Your files ({len(products)}) — read them with comm.get_judgments."
        ]
    width = max(len(str(product.get("ref") or "")) for product in products)
    lines = [header]
    for product in products:
        ref = str(product.get("ref") or "")
        for verdict in product.get("verdicts") or []:
            lines.append(f"  {ref.ljust(width)}  —  {_judgment_cell(verdict)}")
            feedback = verdict.get("feedback")
            if feedback:
                text = feedback if feedback_full else _first_line(feedback)
                lines.append(f"    {one_line(text)}")
            if diffs and verdict.get("suggested_diff"):
                body = str(verdict["suggested_diff"]).splitlines() or [""]
                lines.append(f"    Suggested diff: {body[0]}")
                lines.extend(f"    {line}" if line else "" for line in body[1:])
    return lines


def _first_line(text: Any) -> str:
    """The first non-empty line of an authored body, for the compacted render."""
    for line in str(text).splitlines():
        if line.strip():
            return line
    return ""


def _critic_product_lines(
    worklist: Mapping[str, Any], *, compact: bool = False
) -> list[str]:
    """The Critic's worklist in two blocks, one row per product.

    ``ref — hash — your standing verdict``. The hash is what the Critic passes
    back with its verdict, so it renders in full. A lapsed entry says what moved;
    a withdrawn one says so and, when the verdict it carried fails, that the
    deletion itself needs a verdict.

    The first block is this round's obligation — everything with no counting
    verdict at its current content, the target completion included — and is
    exactly what the report refusal covers. The second lists the verdicts that
    still count, so the Critic can retract one on new grounds and has nothing to
    do otherwise. Both blocks share one ref column width, so the two read as one
    table.

    ``compact`` is this block's own step under the inline budget: the
    ``changed since`` details drop and ref, hash and verdict stay, since the ref
    and the hash are what a verdict is cast with.
    """
    to_judge = list(worklist.get("to_judge") or [])
    standing = list(worklist.get("standing") or [])
    if not to_judge and not standing:
        return []
    width = max(len(str(entry.get("ref") or "")) for entry in (*to_judge, *standing))

    def _row(entry: Mapping[str, Any]) -> str:
        ref = str(entry.get("ref") or "")
        digest = str(entry.get("hash") or "?")
        cell = _standing_line(entry, detail=not compact)
        return f"  {ref.ljust(width)}  —  {digest}  —  {cell}"

    lines: list[str] = []
    if to_judge:
        lines.append(
            f"Products to judge this round ({len(to_judge)}) — "
            "ref, its hash, and your standing verdict; a `draft:` ref is a "
            "prenode, a path is a file or code product, and `target-completion` "
            "is the whole work. Pass the hash back with your verdict; a refused "
            "verdict means the product changed after you read it."
        )
        lines.extend(_row(entry) for entry in to_judge)
    if standing:
        lines.append(
            f"Standing ({len(standing)}) — your verdicts that still count; "
            "re-judge one only on new grounds."
        )
        lines.extend(_row(entry) for entry in standing)
    return lines


def _target_completion_lines(
    blocks: Sequence[Mapping[str, Any]], *, diff: bool = True, detail: bool = True
) -> list[str]:
    """The Author's standing target-completion verdict, one row per critic under
    a header saying what the verdict is on.

    A failing whole-work verdict with every product passing is what asks for
    another round, so the Author reads it beside the per-product feedback rather
    than inferring it from the products. A lapsed verdict keeps its feedback: a
    round of work is what lapses it, and that is when the Author needs the
    reason.
    """
    if not blocks:
        return []
    lines = [
        "Target completion — the Critic's verdict on whether the work, taken "
        "together, achieves this target's deliverables. It is separate from the "
        "verdicts on individual prenodes, and the target does not complete "
        "until it passes."
    ]
    for block in blocks:
        lines.append(
            f"  {_judgment_cell(block, detail=detail)} — {one_line(block.get('feedback'))}"
        )
        if diff and block.get("suggested_diff"):
            body = str(block["suggested_diff"]).splitlines() or [""]
            lines.append(f"  Suggested diff: {body[0]}")
            lines.extend(f"  {line}" if line else "" for line in body[1:])
    if not detail and any(block.get("changed_since") for block in blocks):
        lines.append("  Read what changed with `comm.get_judgments`.")
    return lines


def _standing_line(entry: Mapping[str, Any], *, detail: bool = True) -> str:
    """One product's standing-verdict cell.

    ``detail`` carries the ``changed since`` list; the compacted worklist drops
    it and keeps the verdict.
    """
    verdict = entry.get("verdict")
    if verdict is None:
        return "none yet"
    round_number = entry.get("round")
    where = f"round {round_number}" if round_number is not None else "unrounded"
    if entry.get("vanished"):
        if entry.get("judged_deletion"):
            return f"{verdict} ({where}) — judged the deletion"
        tail = "" if entry.get("approved") else "; judge the deletion"
        return f"{verdict} ({where}) — deleted since{tail}"
    if entry.get("counts"):
        return f"{verdict} ({where})"
    shown = _changed_since_suffix(entry) if detail else ""
    return f"{verdict} ({where}) — changed since{shown}"


def _changed_since_suffix(row: Mapping[str, Any]) -> str:
    changed = row.get("changed_since") or []
    return f": {changed_since_list(changed)}" if changed else ""


def _report_checklist_skeleton(
    success_criteria: Sequence[str], failure_modes: Sequence[str]
) -> list[str]:
    """The report checklist the agent completes in comm.write_report.

    Each bullet is the exact ``text`` of one ``comm.write_report``
    ``success_criteria`` / ``failure_modes`` item (failure modes already in
    ``I DID NOT …`` form). Coverage matches on that text, so reproduce it exactly.
    Rendered as plain text — what the agent copies carries no escaping to
    mis-copy. The item shape (``{text, checked, reason}``) lives in the tool's
    own field contract, so it is not restated here.

    One bullet per item, so each item is ``one_line``d: a newline in an
    author-supplied criterion would otherwise read as further checklist rows.
    Whitespace collapse is the one transformation between the stored item and
    the rendered bullet, and ``comm.write_report``'s coverage rule folds exactly
    that, so a bullet copied from here still covers the item it came from.
    """
    lines: list[str] = [
        "Report checklist — copy each bullet verbatim as the `text` of one "
        "comm.write_report item; add your own items alongside:"
    ]
    if success_criteria:
        lines.append("  success_criteria:")
        lines.extend(f"    - {one_line(text)}" for text in success_criteria)
    if failure_modes:
        lines.append("  failure_modes:")
        lines.extend(f"    - {one_line(text)}" for text in failure_modes)
    return lines


def _criteria_lines(label: str, items: Sequence[Any] | None) -> list[str]:
    """The pre-seed fallback for the checklist block: the brief's own criteria.

    One bullet per item, ``one_line``d for the same reason the skeleton's are.
    """
    items = list(items or [])
    if not items:
        return []
    lines = [f"{label}:"]
    for item in items:
        text = item.get("text") if isinstance(item, Mapping) else item
        lines.append(f"  - {one_line(text)}")
    return lines


def format_comm_write_relay(result: Mapping[str, Any]) -> str:
    """``comm.write_relay`` — the appended relay communication record."""
    rejected = _rejection(result, "comm.write_relay")
    if rejected is not None:
        return rejected
    return f"Relay appended: {result.get('id')}."


def format_comm_get_latest_relay(result: Mapping[str, Any] | None) -> str:
    """``comm.get_latest_relay`` — the most recent relay record, or ``None``."""
    if not result:
        return "No relay recorded."
    payload = result.get("payload") or {}
    lines = [f"Latest relay {result.get('id')}"]
    if payload.get("summary"):
        lines.append(f"Summary: {one_line(payload['summary'])}")
    next_actions = payload.get("next_actions") or []
    if next_actions:
        lines.append("Next actions:")
        lines.extend(f"  - {one_line(action)}" for action in next_actions)
    blockers = payload.get("unresolved_blockers") or []
    if blockers:
        lines.append("Unresolved blockers:")
        lines.extend(f"  - {one_line(blocker)}" for blocker in blockers)
    return "\n".join(lines)


def format_comm_write_report(
    result: Mapping[str, Any], *, warnings: Sequence[str] = ()
) -> str:
    """``comm.write_report`` — the upserted report communication record.

    ``warnings`` carry the backend's point-of-write notes, one line each: the
    audit-capture nudge (an empty record directory on a record-bearing
    dispatch), the completion-gate note on a Critic's complete closing report,
    and the carried-failing-prenodes note on an Author's. Surfaced to the
    authoring agent at point of use, while the round it is reporting on is still
    the one in hand.
    """
    rejected = _rejection(result, "comm.write_report")
    if rejected is not None:
        return rejected
    # Write confirm: the agent authored the report body. Surface only the
    # durable record + the backend-DERIVED flags the agent cannot know it earned
    # (blocked / incomplete) and the assembled artifact count.
    payload = result.get("payload") or {}
    flags = []
    if payload.get("blocked"):
        flags.append("BLOCKED")
    if payload.get("incomplete"):
        flags.append("INCOMPLETE")
    flag_suffix = f" [{', '.join(flags)}]" if flags else ""
    artifacts = payload.get("artifacts") or []
    line = f"Report written: {_row_id(result)}{flag_suffix}."
    if artifacts:
        count = len(artifacts)
        line += f" {count} artifact{'s' if count != 1 else ''} recorded."
    if payload.get("blocked") and payload.get("blocked_on"):
        line += f" Blocked on: {one_line(payload['blocked_on'])}."
    for warning in warnings:
        line += f"\nWARNING: {warning}"
    return line


def format_comm_dismiss_report(result: Mapping[str, Any]) -> str:
    """``comm.dismiss_report`` — the recorded dismissal of a targetless
    blocked/incomplete report.

    A write confirm: the durable record, not the body the caller already had.
    The one fact the caller cannot reconstruct is that the row has left the
    Act-now surfaces, so the confirm says exactly that."""
    rejected = _rejection(result, "comm.dismiss_report")
    if rejected is not None:
        return rejected
    return (
        f"Dismissed report {result.get('id')} — it has left the blocked and "
        "incomplete Act-now surfaces."
    )


def format_comm_get_report(result: Mapping[str, Any]) -> str:
    """``comm.get_report`` — the report communication record."""
    if not result:
        return "No report found."
    payload = result.get("payload") or {}
    lines = [f"Report {_row_id(result)}"]
    # A report written against an abandoned dispatch is a truthful record and is
    # served as one; the annotation says why no loop derivation counts it.
    if result.get("abandoned_lineage"):
        lines.append("[abandoned dispatch]")
    if payload.get("summary"):
        lines.append(f"Summary: {one_line(payload['summary'])}")
    # Lifecycle only: a content flag must not displace the completion signal.
    flags = []
    if payload.get("blocked"):
        flags.append("blocked")
    if payload.get("incomplete"):
        flags.append("incomplete")
    lines.append(f"Status: {', '.join(flags) if flags else 'complete'}")
    open_questions = payload.get("open_questions") or []
    if open_questions:
        lines.append("Open questions:")
        lines.extend(f"  - {one_line(question)}" for question in open_questions)
    # Full-read fields (present only when full=true was requested).
    lines.extend(_report_checklist_lines("Success criteria", payload.get("success_criteria")))
    lines.extend(_report_checklist_lines("Failure modes", payload.get("failure_modes")))
    if payload.get("blocked_on"):
        lines.append(f"Blocked on: {one_line(payload['blocked_on'])}")
    for key, label in (
        ("what_was_tried", "What was tried"),
        ("proposed_recovery_options", "Proposed recovery"),
    ):
        items = payload.get(key) or []
        if items:
            lines.append(f"{label}:")
            lines.extend(f"  - {one_line(item)}" for item in items)
    candidates = payload.get("proposed_guidance_entries") or []
    if candidates:
        lines.append("Proposed guidance candidates:")
        for entry in candidates:
            if isinstance(entry, Mapping):
                # Two spliced sub-fields, each sanitized in its own right: a
                # newline in either would read as further candidate rows.
                title = entry.get("title")
                prefix = f"{one_line(title)}: " if title else ""
                lines.append(f"  - {prefix}{one_line(entry.get('content', ''))}")
    if payload.get("suggested_diff"):
        # Full read: the body renders — the reader (the Author rechecking the
        # critic's findings) re-derives from it rather than fetching further.
        lines.append("Suggested diff:")
        lines.append(str(payload["suggested_diff"]))
    elif payload.get("has_suggested_diff"):
        lines.append("Suggested diff attached — read with full=true.")
    if payload.get("has_guidance_candidates") and not candidates:
        lines.append("Guidance candidates attached — read with full=true.")
    lines.extend(_analyst_judgment_lines(payload))
    return "\n".join(lines)


def _report_checklist_lines(label: str, items: Any) -> list[str]:
    """One of a report's two checklists on the full read, one row per item.

    Each row is the item's tick, its text, and its reason wherever it carries
    one, ticked or not, with ``blocked:`` before the reason of a blocked item.
    A tick is ``checked: true`` and a block ``blocked: true``, the test
    ``comm.write_report`` applies when it derives the report's ``incomplete``
    and ``blocked``. An item that is no mapping renders as its text, unticked.
    Text and reason are spliced as one line each, since a newline in either
    would read as further rows. A value that is no list, or an empty list,
    renders nothing.
    """
    if not isinstance(items, list) or not items:
        return []
    lines = [f"{label}:"]
    for item in items:
        if not isinstance(item, Mapping):
            lines.append(f"  - [ ] {one_line(item)}")
            continue
        tick = "[x]" if item.get("checked") is True else "[ ]"
        row = f"  - {tick} {one_line(item.get('text'))}"
        reason = one_line(item.get("reason"))
        if reason:
            blocked = "blocked: " if item.get("blocked") is True else ""
            row += f" — {blocked}{reason}"
        lines.append(row)
    return lines


def _judgment_items(value: Any) -> list[Any]:
    """The items of one of the Analyst's list-valued judgment keys.

    A list is its members, as written, and a lone mapping is one item, as
    written, so a lone stage or target renders as one. Any other value takes
    :func:`_as_items`' rule, so a bare string is one item rather than a
    sequence of its characters.
    """
    if isinstance(value, (list, tuple)):
        return list(value)
    if isinstance(value, Mapping):
        return [value]
    return _as_items(value)


def _analyst_judgment_lines(payload: Mapping[str, Any]) -> list[str]:
    """Analyst judgment keys, rendered only on a full read.

    The Analyst is the one role with a custom report shape
    (behavior_rule.analyst_report_shape); its judgment rides as top-level
    payload keys comm.write_report persists verbatim. The decision-view trim
    (comm_tools._REPORT_DECISION_FIELDS) omits these keys, so a present key
    means a full read — no explicit gate needed here. Keys follow the
    fragment's documented order; absent/empty keys render nothing.
    """
    lines: list[str] = []
    # Keys render in analyst_report_shape.md order. String fields guard on
    # truthiness (an empty string is absent); the one integer field guards on
    # presence, since 0 is a meaningful distance (at the frontier).
    for key, label in (
        ("question", "Question"),
        ("graph_answer", "Graph answer"),
        ("reasoning", "Reasoning"),
        ("sufficiency", "Sufficiency"),
    ):
        if payload.get(key):
            lines.append(f"{label}: {one_line(payload[key])}")
    referenced = _judgment_items(payload.get("referenced_nodes") or [])
    if referenced:
        joined = ", ".join(one_line(n) for n in referenced)
        lines.append(f"Referenced nodes: {joined}")
    if payload.get("feasibility"):
        lines.append(f"Feasibility: {one_line(payload['feasibility'])}")
    if payload.get("verification_frontier_distance") is not None:
        lines.append(
            f"Verification frontier distance: {payload['verification_frontier_distance']}"
        )
    suggested_stages = _judgment_items(payload.get("suggested_plan") or [])
    if suggested_stages:
        lines.append("Suggested Stages:")
        for stage in suggested_stages:
            if isinstance(stage, Mapping):
                order = stage.get("order")
                desc = stage.get("description", "")
                prefix = f"{order}. " if order is not None else "- "
                lines.append(f"  {prefix}{one_line(desc)}")
            else:
                lines.append(f"  - {one_line(stage)}")
    if payload.get("delta_to_close_gap"):
        lines.append(f"Delta to close gap: {one_line(payload['delta_to_close_gap'])}")
    assumptions = _judgment_items(payload.get("plan_assumptions") or [])
    if assumptions:
        lines.append("Plan assumptions:")
        lines.extend(f"  - {one_line(item)}" for item in assumptions)
    recommended = _judgment_items(payload.get("recommended_targets") or [])
    if recommended:
        lines.append("Recommended targets:")
        for entry in recommended:
            if not isinstance(entry, Mapping):
                lines.append(f"  - {one_line(entry)}")
                continue
            decides = entry.get("decision_unlocked")
            decides_text = f" — decides: {one_line(decides)}" if decides else ""
            lines.append(f"  - {one_line(entry.get('label', ''))}{decides_text}")
            # The analyst writes these free-form; a field that arrives as one
            # string is one item, never a sequence of its characters.
            deliverables = _as_items(entry.get("deliverables"))
            if deliverables:
                lines.append(f"    deliverables: {'; '.join(deliverables)}")
            suggested_stages = _as_items(entry.get("suggested_stages"))
            if suggested_stages:
                lines.append("    suggested stages:")
                lines.extend(
                    f"      {index}. {stage}"
                    for index, stage in enumerate(suggested_stages, start=1)
                )
            for key, label in (
                ("dependencies", "dependencies"),
                ("existing_node_inputs", "existing node inputs"),
            ):
                items = _as_items(entry.get(key))
                if items:
                    lines.append(f"    {label}: {', '.join(items)}")
            for key, label in (("rationale", "rationale"), ("assumptions", "assumptions")):
                value = entry.get(key)
                if isinstance(value, (list, tuple)):
                    value = "; ".join(one_line(v) for v in value)
                if value:
                    lines.append(f"    {label}: {one_line(value)}")
    return lines


def _as_items(value: Any) -> list[str]:
    """A list field's items as strings: ``None`` and a blank string are no
    item, a bare string is one item, a list or tuple is its members (``None``
    and blank members dropped), and anything else is one item, its text.

    Every item is ``one_line``d: each of this helper's callers splices the items
    into a line-structured block (a join, or one numbered row per item), so a
    newline in an analyst-authored entry would read as rows the formatter did
    not emit.
    """
    if value is None:
        return []
    if isinstance(value, str):
        return [one_line(value)] if value.strip() else []
    if isinstance(value, (list, tuple)):
        return [
            one_line(item)
            for item in value
            if item is not None and str(item).strip()
        ]
    return [one_line(value)]


def format_comm_judge_prenode(result: Mapping[str, Any]) -> str:
    """``comm.judge_prenode`` — the prenode-judgment record."""
    rejected = _rejection(result, "comm.judge_prenode")
    if rejected is not None:
        return rejected
    label = result.get("node_label_snapshot") or result.get("product_ref") or "?"
    line = f"Judged `{label}`: {result.get('verdict')}."
    if result.get("suggested_diff"):
        line += " Suggested diff attached."
    return line


def format_comm_judge_file(result: Mapping[str, Any]) -> str:
    """``comm.judge_file`` — the file-product judgment record."""
    rejected = _rejection(result, "comm.judge_file")
    if rejected is not None:
        return rejected
    line = f"Judged `{result.get('product_ref') or '?'}`: {result.get('verdict')}."
    if result.get("suggested_diff"):
        line += " Suggested diff attached."
    return line


def format_comm_judge_target_completion(result: Mapping[str, Any]) -> str:
    """``comm.judge_target_completion`` — the whole-work judgment record."""
    rejected = _rejection(result, "comm.judge_target_completion")
    if rejected is not None:
        return rejected
    label = result.get("node_label_snapshot") or "?"
    line = f"Judged target completion of \"{label}\": {result.get('verdict')}."
    if result.get("suggested_diff"):
        line += " Suggested diff attached."
    return line


def format_comm_get_judgments(result: Mapping[str, Any]) -> str:
    """``comm.get_judgments`` — the standing verdicts on a target's products.

    One row per product per critic, the feedback and the suggested diff in
    full: this is the read the Author works from when its brief was compacted,
    and the read a main makes on a target it holds no brief for, so a body that
    arrived here truncated would defeat the tool.
    """
    target = result.get("target") or {}
    label = target.get("label") or target.get("id") or "?"
    revision = target.get("revision")
    where = f" (revision {revision})" if revision is not None else ""
    lines = [f'Standing verdicts on "{label}"{where}:']
    rows = list(result.get("rows") or [])
    withheld = bool(result.get("withheld"))
    if not rows and not withheld:
        lines.append("  no verdicts yet")
    for row in rows:
        lines.append(f"  {row.get('ref')} — {_judgment_cell(row)}")
        lines.extend(_judgment_body(row, indent="    "))
    if withheld:
        lines.append("Prenode verdicts are not served to this role.")
    return "\n".join(lines)


def _judgment_cell(row: Mapping[str, Any], *, detail: bool = True) -> str:
    """One standing judgment's verdict cell: verdict, critic, round, lapse."""
    verdict = row.get("verdict")
    if verdict is None:
        return "none yet"
    round_number = row.get("round")
    where = f"round {round_number}" if round_number is not None else "unrounded"
    if row.get("vanished"):
        # Withdrawn after the verdict: the product is gone, and the verdict on
        # it is what the Author reads to know whether that was the right fix.
        lapsed = "; judged the deletion" if row.get("judged_deletion") else "; deleted since"
    elif row.get("counts"):
        lapsed = ""
    else:
        lapse = "the work changed since" if row.get("kind") == "target_completion" else "changed since"
        suffix = _changed_since_suffix(row) if detail else ""
        lapsed = f"; lapsed — {lapse}{suffix}"
    return f"{verdict} ({row.get('critic_role_set')}, {where}{lapsed})"


def _judgment_body(row: Mapping[str, Any], *, indent: str) -> list[str]:
    """A standing judgment's feedback and suggested diff, both in full.

    The diff keeps its own line structure — it is the one field a reader works
    through line by line — while the feedback is spliced as one line like every
    other authored body the formatters render into a block.
    """
    lines: list[str] = []
    feedback = row.get("feedback")
    if feedback:
        lines.append(f"{indent}{one_line(feedback)}")
    diff = row.get("suggested_diff")
    if diff:
        body = str(diff).splitlines() or [""]
        lines.append(f"{indent}Suggested diff: {body[0]}")
        lines.extend(f"{indent}{line}" if line else "" for line in body[1:])
    return lines


def format_comm_search(result: Mapping[str, Any]) -> str:
    """``comm.search`` — ``{ok, results, count, total, truncated}`` over matched
    communications."""
    rows = result.get("results") or []
    if not rows:
        return "No matching communications."
    shown = len(rows)
    total = result.get("total")
    # Belt for a payload that set only ``total``: fewer rows than matches IS
    # truncation, whatever the flag says.
    truncated = bool(result.get("truncated")) or (
        isinstance(total, int) and shown < total
    )
    if truncated:
        # Capped by the limit: name the true total so "exactly N matched" and
        # "cut at N" do not read identically.
        header = f"Communications (showing {shown} of {total})"
    else:
        header = f"Communications ({result.get('count', shown)})"
    # A target shared by every row (the target-filtered search) is a property
    # of the request: state it once, not per row.
    targets = {
        str(row.get("target_label") or row.get("target_id") or "")
        for row in rows
        if isinstance(row, Mapping)
    }
    shared_target = targets.copy().pop() if len(targets) == 1 else ""
    if shared_target:
        header += f" — target=`{shared_target}`"
    lines = [header]
    for row in rows:
        line = f"- {_row_id(row, include_target=not shared_target)} [{row.get('kind')}]"
        if row.get("abandoned_lineage"):
            line += " [abandoned dispatch]"
        summary = row.get("summary")
        if summary:
            line += f": {head_with_remainder(summary, SEARCH_SUMMARY_HEAD_CHARS)}"
        lines.append(line)
    return "\n".join(lines)
