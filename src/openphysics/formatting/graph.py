"""Formatters for the ``graph.*`` surface (dual-use — see audience tags).

The agent (MCP) formatters consume the lean ``NodeDetail`` / navigation
dataclasses. The ``human`` formatters at the foot of the module consume the
daemon's richer read dicts (``GET /graph``, ``GET /node/{label}`` — the
``HumanNodeDetail`` shape with private notes, provenance, flag history,
annotations) for the headless CLI.
"""

from __future__ import annotations

from dataclasses import asdict, is_dataclass
from typing import Any, Collection, Mapping, Sequence

from ..common import DraftHandleRecord, NodeRecord
from ..navigation import (
    ChainEntry,
    ContextResult,
    FrontierEntry,
    GraphIndexResult,
    GrepMatch,
    NeighborhoodResult,
    PrenodeQueueEntry,
    SubgraphLine,
    TopologyEntry,
)
from ..search import SearchResult
from ..store import (
    BatchWriteResult,
    DeleteResult,
    DraftWriteResult,
    NodeDetail,
    NodeWriteResult,
)
from ..store.node_models import FlagTipRecord
from ._style import (
    changed_since_list,
    error_block,
    flag_suffix,
    head_with_remainder,
    inherited_flag_suffix,
    node_summary,
    node_summary_line,
    one_line,
    repair_deleted_dependencies_line,
    verb_for_operation,
    warnings_block,
)


def format_graph_index(result: GraphIndexResult) -> str:
    stats = result.statistics
    lines = [
        "Graph Index",
        f"Stable nodes: {stats.total_stable_nodes} "
        f"(locked={stats.per_status.get('locked', 0)}, "
        f"verified={stats.per_status.get('verified', 0)}, "
        f"provisional={stats.per_status.get('provisional', 0)})",
        f"Flagged: {stats.flagged_count}; roots: {stats.root_count}; leaves: {stats.leaf_count}; "
        f"pending prenode: {stats.pending_prenode_count}",
    ]
    for status in ("locked", "verified", "provisional"):
        entries = result.entries_by_status.get(status, [])
        if not entries:
            # The statistics line already carries the zero count.
            continue
        lines.append(f"{status.title()}:")
        for entry in entries:
            # Deviation-only markers, matching the build_policy_marker idiom:
            # the section heading carries the status, and an ordinary
            # unreviewed, unflagged node needs no qualifier.
            markers = ""
            if entry.flagged:
                markers += " [flagged]"
            if entry.review_state == "local_verified":
                markers += " [reviewed]"
            lines.append(f"- {entry.label}{markers}")
    return "\n".join(lines)


def _annotated_refs(refs: Sequence[str], marked: Sequence[str] | None) -> str:
    marked_set = set(marked or [])
    return ", ".join(
        f"{ref} [do not build upon]" if ref in marked_set else ref for ref in refs
    )


def _changed_since(judgment: Mapping[str, Any]) -> str:
    """``: <what changed>`` for a lapsed verdict, the list the Critic's worklist
    row names; empty where the store names nothing."""
    changed = judgment.get("changed_since") or []
    return f": {changed_since_list(changed)}" if changed else ""


def format_prenode(
    record: DraftHandleRecord,
    *,
    judgments: Sequence[Mapping[str, Any]] | None = None,
) -> str:
    """The draft-handle read behind ``graph.get_prenode``."""

    # Stored handles already carry the addressable draft:<stem> form.
    lines = [
        f"Draft handle: {record.draft_handle}",
        f"Resolution: {record.resolution_state}",
    ]
    if record.origin_label:
        lines.append(f"Origin: {record.origin_label}")
    if record.description:
        lines.append(f"Description: {record.description}")
    if record.target_labels:
        lines.append(f"Targets: {', '.join(record.target_labels)}")
    if record.dependencies:
        lines.append(f"Dependencies: {', '.join(record.dependencies)}")
    elif record.origin_label:
        # Stated rather than omitted: the judged hash covers the direct
        # dependencies, so a prenode standing alone is a fact the Critic reads.
        # Without the origin row the list is unknown, not empty.
        lines.append("Dependencies: none")
    removed = getattr(record, "repair_deleted_dependencies", ())
    if removed:
        lines.append(repair_deleted_dependencies_line(removed))
    if record.paper_references:
        lines.append(
            f"Paper references: {_annotated_refs(record.paper_references, record.do_not_build_references)}"
        )
    if record.resolution_note:
        lines.append(f"Resolution note: {record.resolution_note}")
    # After the single-line fields, matching the stable-node path where
    # content is the final field: a prenode's body is what a Critic judges
    # and a Curator transcribes into `store_node`.
    if record.content:
        lines.append(f"Content:\n{record.content}")
    # The hash the Critic passes back with its verdict, beside the content it
    # covers. Rendered in full: the backend compares in full.
    if record.hash:
        lines.append(f"Hash: {record.hash}")
    # The latest closed-round critic judgment(s), delivered with the prenode
    # they address. Last so the multi-line diff never interrupts the field list.
    for judgment in judgments or []:
        lines.append(
            f"Latest critic verdict ({judgment['critic_role_set']}, "
            f"round {judgment['round']}): {judgment['verdict']}"
            + (
                ""
                if judgment.get("counts")
                else f" — lapsed: changed since{_changed_since(judgment)}"
            )
        )
        lines.append(f"Feedback: {judgment['feedback']}")
        if judgment.get("suggested_diff"):
            lines.append("Suggested diff (independently verify it — do not paste):")
            lines.append(str(judgment["suggested_diff"]))
    return "\n".join(lines)


def format_node(record: NodeRecord | NodeDetail) -> str:
    if isinstance(record, NodeDetail):
        detail = record
        record = detail.node
    else:
        detail = None

    lines = [
        f"Node: {record.label}",
        f"Status: {record.status}; review={record.review_state}"
        f"{flag_suffix(record.flagged and record.flag_source != 'inherited', record.flag_reason)}"
        f"{inherited_flag_suffix(record.flag_inherited_from)}",
    ]
    if detail is not None and detail.flag_token:
        lines.append(f"Own flag token: {detail.flag_token}")
    # The review judgment behind the live flag. Its feedback IS the flag
    # reason on the status line, so only the verdict/provenance/diff are added.
    if detail is not None and detail.active_flag_judgment is not None:
        judgment = detail.active_flag_judgment
        judged_by = judgment.role_set or judgment.actor
        lines.append(
            f"Flag judgment: {judgment.verdict} ({judged_by}, {judgment.created_at})"
        )
        if judgment.suggested_diff:
            lines.append("Suggested diff (independently verify it — do not paste):")
            lines.append(str(judgment.suggested_diff))
    lines.append(f"Description: {record.description}")
    if record.dependencies:
        lines.append(f"Dependencies: {', '.join(record.dependencies)}")
    if record.tags:
        lines.append(f"Tags: {', '.join(record.tags)}")
    if record.variables_introduced:
        lines.append(f"Variables introduced: {', '.join(record.variables_introduced)}")
    if record.variables_used:
        lines.append(f"Variables used: {', '.join(record.variables_used)}")
    if record.assumptions:
        lines.append(f"Assumptions: {', '.join(record.assumptions)}")
    if record.paper_references:
        lines.append(
            f"Paper references: {_annotated_refs(record.paper_references, record.do_not_build_references)}"
        )
    if detail is not None and detail.provenance_summary:
        summary = ", ".join(
            f"{backend}={count}" for backend, count in sorted(detail.provenance_summary.items())
        )
        lines.append(f"Provenance: {summary}")
    if detail is not None and detail.annotations:
        lines.append("Annotations:")
        lines.extend(f"- {annotation.content}" for annotation in detail.annotations)
    if detail is not None and detail.draft_handle:
        lines.append(
            f"Draft handle: {detail.draft_handle} [{detail.draft_resolution_state}]"
        )
    # No timestamps on the agent read: change history lives on
    # workflow.get_changes, and a batch read multiplies every constant line.
    lines.append(f"Content:\n{record.content}")
    return "\n".join(lines)


def format_context(
    result: ContextResult,
    *,
    description_cap: int | None = None,
    seen: set[str] | None = None,
) -> str:
    """One inherited-context read.

    ``description_cap`` bounds each upstream result's description at the house
    elision (``head_with_remainder``); the caller reads it from
    ``summaries.context_description_display_cap``. ``None`` leaves the
    descriptions whole.

    ``seen`` is the batch's memory: an upstream node whose label is already in
    it renders as its label and the ``[seen above]`` marker, and a node
    rendered in full is added. One context is a whole-cone read, so a batch of
    entry points into one connected graph repeats the shared ancestry once per
    label without it. ``None`` renders every result in full.
    """
    # Every row here splices an agent-authored field — a variable name, an
    # assumption, an upstream node's description — into a bulleted list, so each
    # goes through `one_line`: without it a field carrying a newline reads as
    # further rows of the block it sits in, and a forged "- dist=0 …" row is
    # indistinguishable from a real upstream result.
    lines = [f"Context for {result.label}"]
    if result.cumulative_variables:
        lines.append("Cumulative variables:")
        for variable, labels in result.cumulative_variables.items():
            lines.append(f"- {one_line(variable)}: {', '.join(labels)}")
    if result.cumulative_assumptions:
        lines.append("Cumulative assumptions:")
        for assumption, labels in result.cumulative_assumptions.items():
            lines.append(f"- {one_line(assumption)}: {', '.join(labels)}")
    if result.available_results:
        lines.append("Available results:")
        for entry in result.available_results:
            if seen is not None and entry.label in seen:
                lines.append(f"- dist={entry.distance} {entry.label} [seen above]")
                continue
            description = (
                head_with_remainder(entry.description, description_cap)
                if description_cap is not None
                else one_line(entry.description)
            )
            lines.append(f"- dist={entry.distance} {entry.label}: {description}")
            if seen is not None:
                seen.add(entry.label)
    if result.shadowing_warnings:
        lines.append("Shadowing warnings:")
        for warning in result.shadowing_warnings:
            lines.append(
                f"- {one_line(warning.variable)}: "
                f"upstream={', '.join(warning.upstream_sources)}"
            )
    if result.cycle_warnings:
        lines.append("Cycle warnings:")
        lines.extend(f"- {warning}" for warning in result.cycle_warnings)
    if len(lines) == 1:
        # An isolated node's context is legitimately empty — say so, or the
        # single-line render reads as a truncated result and provokes a retry.
        lines.append("(no upstream context — the node has no dependencies)")
    return "\n".join(lines)


#: Deepest level still rendered as literal indentation. Beyond it the level is
#: named in a compact ``d<N>`` prefix at a fixed indent, so a rendering costs
#: O(lines) characters rather than O(depth²) — the walk is depth-unbounded by
#: default, and indentation past this point reads as a wall of space anyway.
_SUBGRAPH_MAX_INDENT_DEPTH = 12


def _subgraph_indent(depth: int) -> str:
    if depth <= _SUBGRAPH_MAX_INDENT_DEPTH:
        return "  " * depth
    # ``dist``, not ``d``: in a physics graph ``d`` reads as the dimension.
    return "  " * _SUBGRAPH_MAX_INDENT_DEPTH + f"dist{depth} "


def format_subgraph(
    lines_: Sequence[SubgraphLine],
    *,
    label: str | None = None,
    direction: str | None = None,
    cycle_warnings: Sequence[str] = (),
    description_cap: int | None = None,
) -> str:
    """The walked cone as an indented tree, one line per stable node.

    A node re-reached after it was already expanded renders as its label and
    the ``[seen above]`` marker alone. The contract's line — label, status,
    description, flagged state — is the *node's* line, and the node already has
    one further up; repeating status and description at every re-convergence is
    what made a dense cone's render mostly duplicate bytes.

    ``description_cap`` bounds each description at the house elision
    (``head_with_remainder``); the caller reads it from
    ``summaries.subgraph_description_display_cap``. ``None`` leaves the
    descriptions whole.
    """
    # The header states the request: an upstream and a downstream cone of the
    # same node are different graphs, and the walk direction decides which
    # conclusion the render supports.
    header = "Subgraph"
    if label:
        header += f": {label}"
    if direction:
        header += f" ({direction})"
    lines = [header]
    for entry in lines_:
        indent = _subgraph_indent(entry.depth)
        if entry.revisit:
            lines.append(f"{indent}- {entry.label} [seen above]")
            continue
        marker = " [CYCLE]" if entry.cycle else ""
        if entry.truncated:
            marker = " [depth limit — more not shown]"
        flagged = " [FLAGGED]" if entry.flagged else ""
        description = (
            head_with_remainder(entry.description, description_cap)
            if description_cap is not None
            else one_line(entry.description)
        )
        lines.append(f"{indent}- {entry.label} [{entry.status}] {description}{flagged}{marker}")
    if any(entry.truncated for entry in lines_):
        lines.append(
            "Walk truncated at the depth limit; pass a larger `depth` to expand "
            "the nodes marked [depth limit — more not shown]."
        )
    if cycle_warnings:
        lines.append("Cycle warnings:")
        lines.extend(f"- {warning}" for warning in cycle_warnings)
    return "\n".join(lines)


def format_frontier(kind: str, entries: Sequence[FrontierEntry]) -> str:
    if not entries:
        return f"No {kind} frontier nodes."
    lines = [f"Frontier: {kind}"]
    for entry in entries:
        tags = f" tags={', '.join(entry.tags)}" if entry.tags else ""
        lines.append(
            node_summary_line(
                entry.label,
                entry.status,
                f"{entry.description}{tags}",
                flagged=entry.flagged,
                reason=entry.flag_reason,
            )
        )
    return "\n".join(lines)


def format_prenode_queue(
    entries: Sequence[PrenodeQueueEntry],
    *,
    include_resolved: bool = False,
    judgments: Mapping[str, Sequence[Mapping[str, Any]]] | None = None,
    review_off: Collection[str] | None = None,
) -> str:
    """The queue behind ``graph.get_prenode_queue``. ``review_off`` holds the
    handles whose curation basis is ``review_off`` (the store's
    ``curation_bases``): Critic review is off and no verdict stands at their
    current content."""
    review_off = set(review_off or ())
    heading = "Prenode Queue" if not include_resolved else "Prenode Queue (including resolved)"
    if not entries:
        return f"{heading}: empty."
    # Rows render in recommended order, so the order needs no per-row token.
    entries = sorted(
        entries,
        key=lambda e: (e.recommended_order is None, e.recommended_order),
    )
    if any(entry.blocking_draft_dependencies for entry in entries):
        heading += " (*: blocking)"
    lines = [heading]
    for entry in entries:
        # Blocking members are a subset of dependencies and blocked-ness is
        # exactly "some member blocks": one starred list carries all three.
        blocking = set(entry.blocking_draft_dependencies or [])
        deps = (
            " deps="
            + ", ".join(
                f"{dep}*" if dep in blocking else dep for dep in entry.dependencies
            )
            if entry.dependencies
            else ""
        )
        entry_judgments = (judgments or {}).get(entry.draft_handle, [])
        # Positive APPROVED marker: keyed on "any critic role-set approved",
        # the ``approved`` basis of the curation-readiness rule, which the
        # store's curation_bases holds (multi-critic AND-gating is deferred). A
        # prenode a second critic still objects to shows [APPROVED] and its
        # needs-rework line together — both facts, not a collapsed boolean.
        approved = " [APPROVED]" if any(j.get("approved") for j in entry_judgments) else ""
        unreviewed = not approved and entry.draft_handle in review_off
        if unreviewed:
            # The queue's tag of a prenode curated without a verdict
            approved = " [REVIEW OFF]"
        lines.append(
            f"- {entry.draft_handle} [{entry.resolution_state}]{deps}{approved}"
        )
        if entry.description:
            lines.append(f"  desc: {one_line(entry.description)}")
        # Latest closed-round critic verdicts, unapproved rows only: the queue
        # flags what needs rework; the diff bulk stays on the single-node read.
        for judgment in entry_judgments:
            if judgment.get("approved"):
                continue
            if not judgment.get("counts"):
                # Under a [REVIEW OFF] entry no fresh verdict is awaited: the
                # line ends at what changed.
                awaits = "" if unreviewed else "; awaits a fresh verdict"
                lines.append(
                    f"  lapsed ({judgment['critic_role_set']} "
                    f"r{judgment['round']}): {judgment['verdict']} — changed since"
                    f"{_changed_since(judgment)}{awaits}"
                )
                continue
            lines.append(
                f"  needs rework ({judgment['critic_role_set']} "
                f"r{judgment['round']}): {judgment['verdict']} — "
                f"{one_line(judgment['feedback'])}"
            )
        if entry.target_labels:
            lines.append(f"  targets: {', '.join(entry.target_labels)}")
        if entry.warnings:
            lines.append(f"  warnings: {'; '.join(entry.warnings)}")
        if entry.resolution_note:
            lines.append(f"  note: {one_line(entry.resolution_note)}")
    return "\n".join(lines)


def format_neighborhood(result: NeighborhoodResult) -> str:
    # The centre lives in the header — a bare bullet above "Upstream:" read
    # as the first member of that list. The section headings already say what
    # an empty list is empty of.
    center = result.center
    lines = [
        f"Neighborhood of {center.label} [{center.status}] {one_line(center.description)}"
        f"{flag_suffix(center.flagged and center.flag_source != 'inherited', center.flag_reason)}"
        f"{inherited_flag_suffix(center.flag_inherited_from)}",
    ]
    for heading, entries in (("Upstream:", result.upstream), ("Downstream:", result.downstream)):
        lines.append(heading)
        lines.extend(
            node_summary_line(
                item.label, item.status, item.description,
                flagged=item.flagged and item.flag_source != "inherited", reason=item.flag_reason,
                inherited_from=item.flag_inherited_from,
            )
            for item in entries
        )
        if not entries:
            lines.append("- none")
    return "\n".join(lines)


def format_chain(entries: Sequence[ChainEntry], *, cycle_warnings: Sequence[str] = ()) -> str:
    # get_chain raises on no path, so entries is never empty here. The header
    # carries the request (the endpoints); the annotated bullets ARE the path,
    # in order — no separate arrow line repeating every label.
    lines = [f"Chain: {entries[0].label} -> {entries[-1].label}"]
    for entry in entries:
        lines.append(node_summary_line(entry.label, entry.status, entry.description))
    if cycle_warnings:
        lines.append("Cycle warnings:")
        lines.extend(f"- {warning}" for warning in cycle_warnings)
    return "\n".join(lines)


def format_grep_matches(
    matches: Sequence[GrepMatch],
    *,
    base: str | None = None,
    direction: str | None = None,
    cycle_warnings: Sequence[str] = (),
) -> str:
    # The header states the request: without base and direction, ``dist=`` is
    # uninterpretable — and on a global grep (no base) every distance is 0, so
    # the token is dropped rather than printed as noise.
    if base:
        header = f"Grep matches (base `{base}`, {direction}):"
    else:
        header = "Grep matches:"
    lines = [header] if matches else ["No grep matches."]
    for match in matches:
        dist = f" dist={match.distance}" if base else ""
        lines.append(
            node_summary_line(
                match.label,
                match.status,
                f"{match.description} field={match.field}{dist}",
                flagged=match.flagged,
                reason=match.flag_reason,
            )
        )
        for context in match.contexts:
            lines.append(f"  context: {one_line(context)}")
    if cycle_warnings:
        lines.append("Cycle warnings:")
        lines.extend(f"- {warning}" for warning in cycle_warnings)
    return "\n".join(lines)


def format_flag_tips(tips: Sequence[FlagTipRecord]) -> str:
    if not tips:
        return "No flagged tips."
    lines = ["Flag Tips"]
    for tip in tips:
        reason = f" — {one_line(tip.reason)}" if tip.reason else ""
        # The one fact that routes triage: a repaired tip awaits sign-off,
        # an unrepaired one needs the fix first.
        pending = " [repair pending]" if getattr(tip, "repair_pending", False) else ""
        lines.append(f"- {tip.label} (downstream: {tip.downstream_affected}){pending}{reason}")
    return "\n".join(lines)


def format_search_results(
    results: Sequence[SearchResult], *, total: int | None = None
) -> str:
    if not results:
        return "No search results."
    shown = len(results)
    if total is not None and total > shown:
        # Truncated by limit: say so, or "exactly N matched" and "cut at N"
        # read identically.
        header = f"Search Results (showing {shown} of {total})"
    else:
        header = f"Search Results ({shown})"
    # The searched cone, stated once: it is a property of the request, identical
    # across every row, so a per-row repeat would be pure context cost.
    first = results[0]
    if first.scope != "all":
        header += f" scope={first.scope} ({first.scope_direction})"
    lines = [header]
    # Sibling column order (node_summary_line), no score: the list is already
    # rank-ordered, and an unanchored float invites false precision.
    for result in results:
        lines.append(
            node_summary_line(
                result.label,
                result.status,
                f"{result.description} fields={', '.join(result.matched_fields)}",
                flagged=result.flagged,
                reason=result.flag_reason,
            )
        )
    return "\n".join(lines)


# ── Write-tool formatters ────────────────────────────────────────────────────
#
# Compact agent-facing confirmations for mutating ``graph.*`` calls. See the
# house-style header in ``_style`` for the no-echo rule these follow.
#
# Each takes its tool's typed write result, or the rejection envelope
# ``{ok: false, errors: [{message}]}`` when a domain guard refused the write.
# The two are told apart by shape: only the envelope is a Mapping.


def _rejection(result: Any, tool_id: str) -> str | None:
    """The rejection render for ``result``, or ``None`` when it is a write result.

    Tool id, no tense: nothing was written on this branch, so the header must
    not read as a write that happened and was then rejected."""
    if isinstance(result, Mapping) and not result.get("ok", True):
        return error_block(f"{tool_id} rejected", result.get("errors"))
    return None


def format_store_node(result: NodeWriteResult | Mapping[str, Any]) -> str:
    rejected = _rejection(result, "graph.store_node")
    if rejected is not None:
        return rejected
    if result.node is None:
        return "Stored: (no node returned)" + warnings_block(result.warnings)
    verb = verb_for_operation(result.operation, default="Stored")
    text = f"{verb} {node_summary(result.node)}." + warnings_block(result.warnings)
    # Navigation, not a warning: rendered from the structured field.
    downstream = getattr(result, "direct_downstream", None)
    if downstream:
        text += f"\nDirect downstream: {', '.join(downstream)}."
    return text


#: Characters of the stored description the prenode write-confirm echoes.
_PRENODE_DIGEST_DESCRIPTION_CHARS = 40


def _prenode_digest(result: DraftWriteResult) -> str:
    """The stored prenode's digest, for the write confirm.

    An author verifies a write. Without a digest the only way to see what
    landed is to read the prenode back, which is a tool call per store. The
    digest stays inside the write-confirm convention: the description *head*
    and the content's length are the durable record's shape, not the body the
    caller supplied.
    """
    description: str | None = None
    content: str | None = None
    if result.draft is not None:
        description = result.draft.description
        content = result.draft.content
    if result.node is not None:
        if description is None:
            description = result.node.description
        if content is None:
            content = result.node.content
    segments: list[str] = []
    head = one_line(description)
    if head:
        if len(head) > _PRENODE_DIGEST_DESCRIPTION_CHARS:
            head = head[:_PRENODE_DIGEST_DESCRIPTION_CHARS].rstrip() + "…"
        segments.append(f'"{head}"')
    if content is not None:
        segments.append(f"(content {len(content)} chars)")
    return f" — {' '.join(segments)}" if segments else ""


def format_store_prenode(result: DraftWriteResult | Mapping[str, Any]) -> str:
    rejected = _rejection(result, "graph.store_prenode")
    if rejected is not None:
        return rejected
    parts: list[str] = []
    if result.draft is not None:
        parts.append(f"Stored {result.draft.draft_handle}{_prenode_digest(result)}")
    # The node line adds nothing when it repeats the handle with the constant
    # [prenode] status this tool always writes.
    if result.node is not None and (
        result.draft is None or result.node.label != result.draft.draft_handle
    ):
        parts.append(f"node {node_summary(result.node)}")
    if not parts:
        return "Stored: (no draft/node returned)" + warnings_block(result.warnings)
    return ". ".join(parts) + "." + warnings_block(result.warnings)


def format_store_prenodes_batch(
    results: Sequence[DraftWriteResult] | Mapping[str, Any],
) -> str:
    rejected = _rejection(results, "graph.store_prenodes_batch")
    if rejected is not None:
        return rejected
    lines = [f"Batch result ({len(results)} prenodes stored):"]
    for result in results:
        if result.draft is None:
            lines.append("  - Stored (no draft returned)")
        else:
            lines.append(
                f"  - Stored {result.draft.draft_handle}{_prenode_digest(result)}"
            )
        for warning in result.warnings:
            lines.append(f"    warning: {warning}")
    return "\n".join(lines)


def _nest_under_bullet(detail: str) -> str:
    """Indent a per-item reason's continuation lines under its own bullet."""
    head, separator, tail = detail.partition("\n")
    if not separator:
        return head
    return head + "\n" + "\n".join(f"    {line}" for line in tail.split("\n"))


def format_store_nodes_batch(result: BatchWriteResult | Mapping[str, Any]) -> str:
    rejected = _rejection(result, "graph.store_nodes_batch")
    if rejected is not None:
        return rejected
    creates = sum(1 for op in result.per_node_operation.values() if op == "create")
    updates = sum(1 for op in result.per_node_operation.values() if op == "update")
    noops = sum(1 for op in result.per_node_operation.values() if op == "noop")
    failed = list(result.failed)
    skipped = list(result.skipped)
    summary_bits: list[str] = []
    if creates:
        summary_bits.append(f"{creates} stored")
    if updates:
        summary_bits.append(f"{updates} updated")
    if noops:
        summary_bits.append(f"{noops} unchanged")
    if failed:
        summary_bits.append(f"{len(failed)} failed")
    if skipped:
        summary_bits.append(f"{len(skipped)} skipped")
    if not result.nodes and not result.per_node_warnings and not failed and not skipped:
        return "Batch result: no nodes processed."
    summary = ", ".join(summary_bits) if summary_bits else f"{len(result.nodes)} processed"
    lines = [f"Batch result ({summary}):"]
    for node in result.nodes:
        op = result.per_node_operation.get(node.label, "create")
        verb = verb_for_operation(op, default="Stored")
        lines.append(f"  - {verb} {node_summary(node)}")
    # The caller fixes the failures and resubmits those together with the
    # skipped items — not the whole batch: an already-stored item re-sent
    # without `may_update` is refused as a collision.
    for outcome in failed:
        lines.append(
            f"  - nodes[{outcome.index}] ({outcome.label}) failed: "
            f"{_nest_under_bullet(outcome.reason)}"
        )
    for outcome in skipped:
        lines.append(
            f"  - nodes[{outcome.index}] ({outcome.label}) skipped: "
            f"{_nest_under_bullet(outcome.reason)}"
        )
    if result.per_node_warnings:
        lines.append("Per-node warnings:")
        for label, warnings in result.per_node_warnings.items():
            for warning in warnings:
                lines.append(f"  - {label}: {warning}")
    return "\n".join(lines)


_JUDGE_EFFECT_TEXT = {
    "review_pass": "review pass recorded",
    "flagged": "node flagged",
    "unflagged": "own flag cleared",
    "flag_stands": "agent flag clearing is disabled; the flag stands for the user to clear",
    "inherited_flag_stands": "inherited flag stands",
    "recorded": "recorded",
}


def format_judge_node(result: Mapping[str, Any]) -> str:
    """``graph.judge_node`` — the judgment record plus the state effect the
    system derived from it. The node's flag suffix is dropped: a flagging
    verdict's reason is the feedback the caller just supplied (no-echo).
    When the MCP layer attaches ``suggested_next`` (advisory crawl
    continuation), it renders as a trailing line."""
    rejected = _rejection(result, "graph.judge_node")
    if rejected is not None:
        return rejected
    node = result.get("node")
    label = result.get("node_label_snapshot") or "?"
    status = f" [{node.status}]" if node is not None else ""
    effects = result.get("effects") or []
    clear = result.get("clear")
    effect_text = "; ".join(
        _JUDGE_EFFECT_TEXT.get(effect, effect) for effect in effects
        if clear is None or effect != "unflagged"
    )
    line = f"Judged {label}{status}: {result.get('verdict')}"
    line += f" — {effect_text}." if effect_text else "."
    if clear is not None:
        line += " " + _clear_summary(label, clear)
    elif "inherited_flag_stands" in effects and node is not None:
        line += inherited_flag_suffix(node.flag_inherited_from)
    if "suggested_next" in result:
        suggestion = result.get("suggested_next")
        if suggestion:
            line += f"\nSuggested next node: {suggestion['label']}."
        else:
            line += "\nNo reviewable nodes remain."
    return line


def format_flag_node(result: Mapping[str, Any]) -> str:
    """``graph.flag_node`` — an incidental verdict and what the threshold made
    of it. The feedback is the caller's own text and does not render back (the
    no-echo rule ``format_judge_node`` documents). A verdict that falls below
    the threshold names the bar, so the caller learns it once instead of
    probing for it."""
    rejected = _rejection(result, "graph.flag_node")
    if rejected is not None:
        return rejected
    node = result.get("node")
    label = result.get("node_label_snapshot") or "?"
    status = f" [{node.status}]" if node is not None else ""
    verdict = result.get("verdict")
    if "flagged" in (result.get("effects") or []):
        return f"Flagged {label}{status}: {verdict}."
    threshold = result.get("threshold")
    bar = f" ({threshold})" if threshold else ""
    line = f"Recorded {verdict} on {label}{status} — below the flag threshold{bar}. This verdict raised no flag."
    if node is not None and node.flagged and node.flag_source != "inherited":
        line += f" {label} still has its own flag."
    if node is not None and node.flag_inherited_from:
        line += f" {label} still inherits a flag from {node.flag_inherited_from}."
    return line


def format_propose_node_edit(result: Mapping[str, Any]) -> str:
    """``graph.propose_node_edit`` — the durable outcome is the queued proposal,
    not an edit: the subject is untouched until the user accepts. Field names
    only; the proposed values are the caller's own text (the no-echo rule)."""
    rejected = _rejection(result, "graph.propose_node_edit")
    if rejected is not None:
        return rejected
    fields = ", ".join(result.get("proposed_fields") or [])
    return (
        f"Proposed edit {result.get('id')} on {result.get('subject')}: {fields}. "
        "Nothing is written until the user reviews the diff and accepts it."
    )


def _clear_summary(label: str, receipt: Any) -> str:
    clear = asdict(receipt) if is_dataclass(receipt) else receipt
    if clear["outcome"] == "noop":
        return f"{label} had no own flag to clear."
    line = f"Cleared the own flag on {label}."
    if clear.get("flag_inherited_from"):
        line += f" {label} still inherits a flag from {clear['flag_inherited_from']}."
    return (
        f"{line} Released {len(clear['released'])} from inheritance, "
        f"left {len(clear['unflagged'])} unflagged, and reopened {len(clear['reopened'])} for review."
    )


def format_unflag_node(result: NodeWriteResult | Mapping[str, Any]) -> str:
    rejected = _rejection(result, "graph.unflag_node")
    if rejected is not None:
        return rejected
    if result.node is None:
        return "Unflagged: (no node returned)" + warnings_block(result.warnings)
    line = (_clear_summary(result.node.label, result.clear) if result.clear is not None
            else f"Unflagged {result.node.label} [{result.node.status}].")
    return line + warnings_block(result.warnings)


def _dependency_delete_receipt(labels: Sequence[str]) -> str:
    if not labels:
        return ""
    return f" Removed this dependency from {', '.join(labels)}."


def format_delete_node(result: DeleteResult | Mapping[str, Any]) -> str:
    rejected = _rejection(result, "graph.delete_node")
    if rejected is not None:
        return rejected
    line = f"Deleted {result.deleted_label}."
    affected = [*result.affected_dependents, *result.affected_drafts]
    return line + (_dependency_delete_receipt(affected) or " No dependents affected.") + warnings_block(result.warnings)


def format_delete_prenode(result: DraftWriteResult | Mapping[str, Any]) -> str:
    rejected = _rejection(result, "graph.delete_prenode")
    if rejected is not None:
        return rejected
    # The backend abandons the draft rather than dropping the row; the
    # agent-facing contract is deletion, so that is all the confirm says.
    handle = result.draft.draft_handle if result.draft is not None else "?"
    return f"Deleted {handle}." + warnings_block(result.warnings)


def format_my_prenodes(
    records: Sequence[DraftHandleRecord],
    *,
    judgments: Mapping[str, Sequence[Mapping[str, Any]]] | None = None,
) -> str:
    if not records:
        return "No open prenodes remain on the queue."
    lines = [f"My prenodes ({len(records)})"]
    for record in records:
        deps = f" deps={', '.join(record.dependencies)}" if record.dependencies else ""
        lines.append(f"- {record.draft_handle}: {one_line(record.description)}{deps}")
        removed = getattr(record, "repair_deleted_dependencies", ())
        if removed:
            lines.append("  " + repair_deleted_dependencies_line(removed))
        if record.hash:
            lines.append(f"  hash: {record.hash}")
        # The standing verdict per critic, on the row it judges; the feedback
        # and diff bulk stay on the single-prenode read.
        for judgment in (judgments or {}).get(record.draft_handle, []):
            lines.append(
                f"  latest critic verdict ({judgment['critic_role_set']} "
                f"r{judgment['round']}): {judgment['verdict']}"
                + (
                    ""
                    if judgment.get("counts")
                    else f" — lapsed: changed since{_changed_since(judgment)}"
                )
            )
    return "\n".join(lines)


def format_mark_draft_resolved(result: DraftWriteResult | Mapping[str, Any]) -> str:
    rejected = _rejection(result, "graph.mark_draft_resolved")
    if rejected is not None:
        return rejected
    parts: list[str] = []
    if result.draft is not None:
        # The verb IS the resolution state — "Resolved X -> none (abandoned)"
        # asserted the opposite of what happened.
        if result.draft.resolution_state == "abandoned":
            parts.append(f"Abandoned {result.draft.draft_handle}")
        else:
            targets = ", ".join(result.draft.target_labels) if result.draft.target_labels else "none"
            parts.append(f"Resolved {result.draft.draft_handle} -> {targets}")
    if result.node is not None:
        parts.append(f"node {node_summary(result.node)}")
    if not parts:
        return "Resolved: (no draft/node returned)" + warnings_block(result.warnings)
    return ". ".join(parts) + "." + warnings_block(result.warnings)


# ── Node-list reads ──────────────────────────────────────────────────────────
#
# Both receive a list of compact node-summary dicts (label, status, flagged,
# flag_reason, description, tags, created_at, updated_at).


def _node_summary_rows(heading: str, nodes: Sequence[Mapping[str, Any]]) -> str:
    if not nodes:
        return f"{heading}: none."
    lines = [heading]
    for node in nodes:
        tags = node.get("tags") or []
        tag_suffix = f" tags={', '.join(tags)}" if tags else ""
        lines.append(
            node_summary_line(
                node["label"],
                node["status"],
                f"{node['description']}{tag_suffix}",
                flagged=bool(node.get("flagged")) and node.get("flag_source") != "inherited",
                reason=node.get("flag_reason"),
                inherited_from=node.get("flag_inherited_from"),
            )
        )
    return "\n".join(lines)


def format_graph_get_nodes_by_status(
    result: Sequence[Mapping[str, Any]],
    *,
    status: str | None = None,
    flagged: bool | None = None,
    target: str | None = None,
    from_draft: str | None = None,
    total: int | None = None,
    offset: int = 0,
) -> str:
    """``graph.get_nodes_by_status`` — node-summary dicts for the requested status.

    The heading states the query, so an empty render names which filter came
    back empty. ``result`` is one page of a ``total``-row set starting at
    ``offset``; when the page is the whole set the render carries no paging
    clauses at all, so an ordinary-sized graph reads exactly as an unpaged
    list. A partial page states the span it shows and points at the call that
    fetches the next one, or says the list ends here. Every filter the caller
    passed rides both the heading and the next-page call, so following the
    pointer walks the same set."""
    filters = [str(status)] if status else []
    if flagged is not None:
        filters.append("flagged" if flagged else "unflagged")
    if target:
        filters.append(f"target={target}")
    if from_draft:
        filters.append(f"from_draft={from_draft}")
    heading = "Nodes by Status" + (f" ({', '.join(filters)})" if filters else "")
    if total is None:
        total = len(result)
    if offset > 0 and not result:
        # An offset past the end: the span clause has nothing to state, and the
        # only useful datum is that the walk is over.
        return f"{heading}: {total} total (label order)\nEnd of list"
    paged = offset > 0 or len(result) < total
    if paged:
        heading += (
            f": {total} total, showing {offset + 1}–{offset + len(result)} (label order)"
        )
    rendered = _node_summary_rows(heading, result)
    if not paged:
        return rendered
    next_offset = offset + len(result)
    if next_offset < total:
        arguments = [f"status='{status}'"] if status else []
        if flagged is not None:
            arguments.append(f"flagged={flagged}")
        if target:
            arguments.append(f"target='{target}'")
        if from_draft:
            arguments.append(f"from_draft='{from_draft}'")
        arguments.append(f"offset={next_offset}")
        rendered += (
            f"\nNext page: graph.get_nodes_by_status({', '.join(arguments)})"
        )
    else:
        rendered += "\nEnd of list"
    return rendered


#: Labels a scoped ``graph.get_topology`` heading names before it counts the rest.
_TOPOLOGY_HEADING_LABELS = 3

#: Dependencies a ``graph.get_topology`` row names before it counts the rest.
_TOPOLOGY_DEPENDENCY_LIMIT = 12


def _bounded(labels: Sequence[str], limit: int) -> str:
    """``labels`` joined, the first ``limit`` named and the rest counted."""
    head = ", ".join(labels[:limit])
    remainder = len(labels) - limit
    return f"{head} (+{remainder} more)" if remainder > 0 else head


def format_graph_get_topology(
    rows: Sequence[TopologyEntry],
    *,
    labels: Sequence[str] = (),
    total: int | None = None,
    offset: int = 0,
) -> str:
    """``graph.get_topology`` — one page of the dependency-order listing.

    ``rows`` is the page of a ``total``-row listing starting at ``offset``; a
    row keeps its place in the whole listing, so a second page counts on from
    the first. A listing that fits one page carries no span and no last line.
    ``labels`` are the call's own, named in the heading and carried by the
    next-page call, so following it walks the same listing.
    """
    labels = list(labels)
    if total is None:
        total = len(rows)
    if not labels and total == 0:
        return "Topology: no stable nodes."
    if labels:
        heading = f"Topology to reach {_bounded(labels, _TOPOLOGY_HEADING_LABELS)}"
        count = f"{total} node" if total == 1 else f"{total} nodes"
    else:
        heading = "Topology"
        count = f"{total} stable node" if total == 1 else f"{total} stable nodes"
    if offset > 0 and not rows:
        return f"{heading}: {count} (dependency order)\nEnd of list"
    paged = offset > 0 or len(rows) < total
    span = f", showing {offset + 1}–{offset + len(rows)}" if paged else ""
    lines = [f"{heading}: {count}{span} (dependency order)"]
    for position, row in enumerate(rows, start=offset + 1):
        state = f"{row.status}, reviewed" if row.reviewed else row.status
        marks = (" [FLAGGED]" if row.flagged else "") + (" [CYCLE]" if row.cycle else "")
        dependencies = (
            _bounded(row.dependencies, _TOPOLOGY_DEPENDENCY_LIMIT)
            if row.dependencies
            else "(none)"
        )
        lines.append(f"{position}. {row.label} [{state}]{marks} ← {dependencies}")
    if paged:
        next_offset = offset + len(rows)
        if next_offset < total:
            arguments = []
            if labels:
                quoted = ", ".join(f"'{label}'" for label in labels)
                arguments.append(f"labels=[{quoted}]")
            arguments.append(f"offset={next_offset}")
            lines.append(f"Next page: graph.get_topology({', '.join(arguments)})")
        else:
            lines.append("End of list")
    return "\n".join(lines)


def format_graph_get_recent(
    result: Sequence[Mapping[str, Any]], *, sort_by: str | None = None
) -> str:
    """``graph.get_recent`` — node-summary dicts for the most recent nodes; the
    heading names the recency axis the rows are ordered by."""
    heading = "Recent Nodes" + (f" (by {sort_by})" if sort_by else "")
    return _node_summary_rows(heading, result)


# ── Human (CLI) read formatters ──────────────────────────────────────────────
#
# The daemon graph reads (``GET /graph``, ``GET /node/{label}``) return rich
# dicts — ``get_full_graph`` and the ``HumanNodeDetail`` shape — that carry more
# than the lean agent view: private ``notes``, full provenance, flag history,
# annotations, and dependent details. These ``human``-audience formatters render
# that richer view for the headless CLI; they
# consume the daemon dict, not the agent dataclass the agent formatters take.


def _detail_label(detail: Mapping[str, Any]) -> str:
    label = detail.get("label") or detail.get("id") or "-"
    status = detail.get("status")
    return f"{label} [{status}]" if status else str(label)


def format_node_full_human(result: Mapping[str, Any]) -> str:
    """Audience: human. ``GET /node/{label}`` — the rich ``HumanNodeDetail`` dict
    (private notes, provenance, flag history, annotations, dependents)."""
    # A bare ``draft:`` handle (resolved multi-target / no origin node) serializes
    # a ``DraftHandleRecord`` — ``{draft_handle, resolution_state, target_labels,
    # origin_label, description, content, ...}``, no ``node`` key and the fields
    # *unprefixed* (the ``HumanNodeDetail`` path keeps a non-None ``node`` and the
    # prefixed ``draft_*`` keys, so it never reaches here). A resolved multi-target
    # draft still carries both fields — resolution leaves ``origin_node_id`` set, so
    # the husk row supplies ``content``. Only an *abandoned* draft is nulled out
    # (``_abandon_draft``), and there ``content`` is None while ``description``,
    # living on the handle row itself, survives.
    if result.get("node") is None and result.get("draft_handle"):
        lines = [
            f"Draft Handle: {result.get('draft_handle')}",
            f"Resolution: {result.get('resolution_state')}",
            f"Origin: {result.get('origin_label') or '-'}",
            f"Description: {result.get('description') or '-'}",
            f"Targets: {', '.join(result.get('target_labels') or []) or '-'}",
        ]
        lines.append(f"Content:\n{result.get('content') or '-'}")
        return "\n".join(lines)
    node = result.get("node") or {}
    lines = [
        f"Node: {node.get('label')}",
        f"Status: {node.get('status')}; review={node.get('review_state')}"
        f"{flag_suffix(bool(node.get('flagged')) and node.get('flag_source') != 'inherited', node.get('flag_reason'))}"
        f"{inherited_flag_suffix(node.get('flag_inherited_from'))}",
        f"Description: {node.get('description') or '-'}",
        f"Dependencies: {', '.join(node.get('dependencies') or []) or '-'}",
        f"Tags: {', '.join(node.get('tags') or []) or '-'}",
        f"Variables introduced: {', '.join(node.get('variables_introduced') or []) or '-'}",
        f"Variables used: {', '.join(node.get('variables_used') or []) or '-'}",
        f"Assumptions: {', '.join(node.get('assumptions') or []) or '-'}",
        f"Paper references: {_annotated_refs(node.get('paper_references') or [], node.get('do_not_build_references')) or '-'}",
    ]
    if result.get("flag_token"):
        lines.append(f"Own flag token: {result['flag_token']}")
    if node.get("notes"):
        lines.append(f"Notes (private): {node.get('notes')}")
    dependents = result.get("dependent_details") or []
    if dependents:
        lines.append(f"Dependents: {', '.join(_detail_label(d) for d in dependents)}")
    provenance = result.get("provenance") or []
    if provenance:
        lines.append(f"Provenance: {len(provenance)} record(s)")
    annotations = result.get("annotations") or []
    if annotations:
        lines.append(f"Annotations: {len(annotations)}")
    flag_history = result.get("flag_history") or []
    if flag_history:
        lines.append(f"Flag history: {len(flag_history)} event(s)")
    lines.append(f"Created: {node.get('created_at')}; updated: {node.get('updated_at')}")
    lines.append(f"Content:\n{node.get('content') or '-'}")
    return "\n".join(lines)


def format_delete_node_human(result: Mapping[str, Any]) -> str:
    """Audience: human. ``POST /node/{label}/delete`` — the serialized ``DeleteResult``
    (``{deleted_label, affected_dependents, affected_drafts, warnings}``)."""
    label = result.get("deleted_label") or "?"
    line = f"Deleted {label}."
    affected = result.get("affected_dependents") or []
    if affected:
        line += f" Affected dependents: {', '.join(affected)}."
    line += _dependency_delete_receipt(result.get("affected_drafts") or [])
    warnings = result.get("warnings") or []
    if warnings:
        line += "\n" + warnings_block(warnings)
    return line


def format_node_write_human(result: Mapping[str, Any], *, verb: str = "Wrote") -> str:
    """Audience: human. A node-write confirmation from the daemon ``NodeWriteResult``
    dict (``{node, operation, warnings, direct_downstream}``) — the human shadow of
    flag/unflag/lock/unlock/rename/judge/store. The agent ``format_*`` writers
    take the ``NodeWriteResult`` dataclass (attribute access); this consumes the
    serialized dict the daemon returns. (Delete returns a different shape —
    ``DeleteResult`` — see :func:`format_delete_node_human`.)
    """
    node = result.get("node") if isinstance(result.get("node"), Mapping) else {}
    label = str(node.get("label") or result.get("label") or "?")
    if result.get("clear") is not None:
        return _clear_summary(label, result["clear"]) + warnings_block(result.get("warnings") or [])
    bits = [f"{verb} {label}"]
    status = node.get("status")
    if status:
        bits.append(f"[{status}]")
    # Flag state with its reason — and never doubling a "Flagged" verb.
    if node.get("flagged") and node.get("flag_source") != "inherited" and verb != "Flagged":
        bits.append(flag_suffix(True, node.get("flag_reason")).strip())
    line = " ".join(bits) + inherited_flag_suffix(node.get("flag_inherited_from")) + "."
    warnings = result.get("warnings") or []
    if warnings:
        line += "\n" + warnings_block(warnings)
    return line


def format_annotation_write_human(result: Mapping[str, Any]) -> str:
    """Audience: human. ``POST /node/{label}/annotate`` — the annotation row
    (``{annotation_id, content, node_id, ...}``)."""
    return f"Annotation {result.get('annotation_id')} written: {result.get('content', '')}"


def format_graph_human(result: Mapping[str, Any]) -> str:
    """Audience: human. ``GET /graph`` — the full renderable graph (nodes + edges)."""
    nodes = result.get("nodes") or []
    if not nodes:
        return "Graph: empty (no nodes)."
    count = len(nodes)
    lines = [f"Graph: {count} node{'s' if count != 1 else ''}"]
    for node in nodes:
        lines.append(
            node_summary_line(
                node.get("label"),
                node.get("status"),
                node.get("description") or "",
                flagged=bool(node.get("flagged")) and node.get("flag_source") != "inherited",
                reason=node.get("flag_reason"),
                inherited_from=node.get("flag_inherited_from"),
            )
        )
    return "\n".join(lines)
