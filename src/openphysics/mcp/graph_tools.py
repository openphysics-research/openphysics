"""``graph.*`` MCP tools — node reads, writes, prenode-queue access.

Reads dispatch through ``backend.navigation`` (and ``backend.search`` for
``graph.search``); writes go through ``backend.store``. Tools carrying the
``prenode_specific`` classification reach only the roles whose contract
marks them as prenode participants during composition; the rest are
``graph_walking`` (reads) or ``writeable_artifact`` (writes). The
graph-walking reads address the stable graph only: a draft handle is read
through ``graph.get_prenode``.
"""

from __future__ import annotations

from contextlib import nullcontext
from typing import Any, Literal

from ..common import DraftHandleRecord
from ..errors import NotFoundError, OpenPhysicsError, ValidationError
from ..project import DEFAULT_CONFIG
from ..vocab import VERDICT
from ._error_envelope import envelope_domain_errors
from ._page_size import list_page_size
from ._signatures import optional_param, required_param, tool_signature
from .registry import mcp_tool


# Every weighted field of the search engine, in weight order. The default field
# set stays label/tags/description; this enum is the full set a caller may opt
# into.
_SEARCH_FIELD = Literal[
    "label",
    "tags",
    "variables_introduced",
    "description",
    "variables_used",
    "assumptions",
    "content",
]

# The set ``navigation.grep`` will substring-search, listed default-first. The
# enum keeps a mistyped name a schema rejection; the navigation layer rejects
# the same set for callers that reach it without the schema.
_GREP_FIELD = Literal[
    "variables_introduced",
    "variables_used",
    "assumptions",
    "content",
    "label",
    "tags",
    "description",
]


# The lifecycle statuses ``graph.get_nodes_by_status`` browses. Tool-local, and
# deliberately narrower than the shared ``Status`` vocab: this surface addresses
# the stable graph, and prenode discovery is ``graph.get_prenode_queue``. The
# enum makes the boundary a schema rejection before the handler runs.
_StableStatus = Literal["provisional", "verified", "locked"]


def _require_brief_target(active_brief: Any, tool_id: str) -> str:
    """The target of the brief in hand, for the prenode emission tools.

    Every prenode belongs to a target, and the agent surfaces read it off the
    brief rather than taking it as a parameter. A dispatch with no brief bound, or
    under a brief carrying no target, has no loop to record the emission under.
    """
    target_id = active_brief.get("target_id") if active_brief else None
    if not target_id:
        raise ValidationError(
            f"{tool_id} needs the target of the brief it is working under: every "
            f"prenode belongs to a target. Call comm.get_brief(brief_id) first, "
            f"and emit under a brief dispatched for a target."
        )
    return str(target_id)


def _node_summary(node: Any) -> dict[str, Any]:
    """Node summary shared by the graph read tools.

    Used by ``graph.get_nodes_by_status`` / ``graph.get_recent`` since no
    dedicated formatter exists; the JSON shape is the contract.
    """

    return {
        "label": node.label,
        "status": node.status,
        "flagged": node.flagged,
        "flag_reason": node.flag_reason,
        "flag_source": getattr(node, "flag_source", None),
        "flag_inherited_from": getattr(node, "flag_inherited_from", None),
        "description": node.description,
        "tags": list(node.tags),
        "created_at": node.created_at,
        "updated_at": node.updated_at,
    }


def _stable_node(backend: Any, label: str) -> Any:
    """The stable-node read behind ``graph.get_node`` / ``graph.get_nodes``.

    ``store.get_node`` serves both address spaces; these tools address the
    stable graph only, so a draft handle is refused here in the store's own
    not-found phrasing rather than resolved into a prenode read. Prenodes are
    read through ``graph.get_prenode``.
    """

    result = backend.store.get_node(label)
    if isinstance(result, DraftHandleRecord):
        raise NotFoundError(f"Stable node not found: {result.draft_handle}")
    return result


# --------------------------------------------------------------------------- #
# Read tools (classification: graph_walking, except prenode-specific reads).  #
# --------------------------------------------------------------------------- #


@mcp_tool(
    tool_id="graph.get_index",
    namespace="graph",
    classification="graph_walking",
    signature=tool_signature(),
    description="Retrieve the graph index: statistics plus every stable node grouped by status.",
)
def graph_get_index(backend: Any) -> str:
    result = backend.navigation.get_graph_index()
    return backend.formatting.format_graph_index(result)


@mcp_tool(
    tool_id="graph.get_node",
    namespace="graph",
    classification="graph_walking",
    signature=tool_signature(required_param("label", str)),
    description="Retrieve one stable node by label.",
)
def graph_get_node(backend: Any, *, label: str) -> str:
    # ``backend.store.get_node`` returns the rich ``NodeDetail`` (annotations,
    # provenance summary, draft-handle linkage) the contract requires;
    # ``backend.navigation.get_node`` strips those down to a bare
    # ``NodeRecord`` and would lose the doc-mandated annotations row.
    return backend.formatting.format_node(_stable_node(backend, label))


@mcp_tool(
    tool_id="graph.get_nodes",
    namespace="graph",
    classification="graph_walking",
    signature=tool_signature(required_param("labels", list[str])),
    description=(
        "Batch graph.get_node: labels is a list of stable-node labels; "
        "returns each full node read in order. A label that does not resolve "
        "renders an error line for that item instead of failing the batch."
    ),
)
def graph_get_nodes(backend: Any, *, labels: list[str]) -> str:
    if not isinstance(labels, list) or not labels:
        raise ValidationError("labels must be a non-empty list of node labels.")
    sections: list[str] = []
    for label in labels:
        try:
            result = _stable_node(backend, str(label))
        except (NotFoundError, ValidationError) as exc:
            # Per-item soft failure: one bad label must not cost the caller
            # the rest of the batch.
            sections.append(str(exc))
            continue
        sections.append(backend.formatting.format_node(result))
    return "\n\n".join(sections)


@mcp_tool(
    tool_id="graph.get_nodes_by_status",
    namespace="graph",
    classification="graph_walking",
    signature=tool_signature(
        optional_param("status", _StableStatus | None),
        optional_param("flagged", bool | None),
        optional_param("target", str | None),
        optional_param("from_draft", str | None),
        optional_param("offset", int, 0),
    ),
    description=(
        "List stable nodes. status filters to one status; omitted lists every "
        "stable node. flagged filters by flag state. target= filters to nodes "
        "produced for that target (label or id); from_draft= filters to the "
        "stable nodes a draft handle resolved into. Rows come in label order, "
        "one page at a time; offset starts the page, and the render names the "
        "next call when more rows follow."
    ),
)
def graph_get_nodes_by_status(
    backend: Any,
    *,
    status: _StableStatus | None = None,
    flagged: bool | None = None,
    target: str | None = None,
    from_draft: str | None = None,
    offset: int = 0,
) -> str:
    if not isinstance(offset, int) or isinstance(offset, bool) or offset < 0:
        raise ValidationError("offset must be a non-negative integer.")
    nodes = [node for node in backend.store.list_nodes() if node.status != "prenode"]
    if status is not None:
        nodes = [node for node in nodes if node.status == status]
    if flagged is not None:
        nodes = [node for node in nodes if node.flagged is flagged]
    if target is not None:
        # Resolved through the shared label/id chokepoint, so an unknown target
        # is a refusal naming the caller's own reference rather than an empty
        # page indistinguishable from a target that produced nothing.
        target_id = backend.resolve_target(target)
        nodes = [node for node in nodes if node.target_id == target_id]
    if from_draft is not None:
        resolved = set(backend.store.draft_resolution_labels(from_draft))
        nodes = [node for node in nodes if node.label in resolved]
    page_size = list_page_size(backend)
    page = nodes[offset : offset + page_size]
    return backend.formatting.format_graph_get_nodes_by_status(
        [_node_summary(node) for node in page],
        status=status,
        flagged=flagged,
        target=target,
        from_draft=from_draft,
        total=len(nodes),
        offset=offset,
    )


@mcp_tool(
    tool_id="graph.get_topology",
    namespace="graph",
    classification="graph_walking",
    signature=tool_signature(
        optional_param("labels", list[str] | None),
        optional_param("offset", int, 0),
    ),
    description=(
        "The stable graph in dependency order. With no labels: every stable "
        "node, each after all of its dependencies, the nodes of a dependency "
        "cycle together and marked [CYCLE]. With labels: those nodes and every "
        "node upstream of them that is not yet trusted (verified or locked, "
        "and unflagged), in the order a review takes them; a node leaves that "
        "listing once it is trusted, so read it again from the start after "
        "verifying rows. A row "
        "carries the label, status, review and flag state and the direct "
        "dependencies, never content — read bodies with graph.get_nodes for "
        "the slice in hand. One page at a time; offset starts the page, and "
        "the render names the next call when more rows follow."
    ),
)
def graph_get_topology(
    backend: Any,
    *,
    labels: list[str] | None = None,
    offset: int = 0,
) -> str:
    if not isinstance(offset, int) or isinstance(offset, bool) or offset < 0:
        raise ValidationError("offset must be a non-negative integer.")
    if labels is not None and (
        not isinstance(labels, list)
        or not all(isinstance(label, str) for label in labels)
    ):
        raise ValidationError("labels must be a list of node labels.")
    # An empty list is no labels; a repeated label is one.
    requested = list(dict.fromkeys(labels or []))
    rows = backend.navigation.get_topology(requested or None)
    page_size = list_page_size(backend)
    return backend.formatting.format_graph_get_topology(
        rows[offset : offset + page_size],
        labels=requested,
        total=len(rows),
        offset=offset,
    )


@mcp_tool(
    tool_id="graph.get_recent",
    namespace="graph",
    classification="graph_walking",
    signature=tool_signature(
        optional_param("limit", int, 10),
        optional_param("sort_by", Literal["updated_at", "created_at"], "updated_at"),
    ),
    description=(
        "List the most recently modified stable nodes. limit caps the count."
    ),
)
def graph_get_recent(
    backend: Any,
    *,
    limit: int = 10,
    sort_by: Literal["updated_at", "created_at"] = "updated_at",
) -> str:
    if sort_by not in {"updated_at", "created_at"}:
        raise ValidationError("sort_by must be 'updated_at' or 'created_at'")
    nodes = [node for node in backend.store.list_nodes() if node.status != "prenode"]
    nodes.sort(key=lambda item: getattr(item, sort_by), reverse=True)
    return backend.formatting.format_graph_get_recent(
        [_node_summary(node) for node in nodes[:limit]], sort_by=sort_by
    )


@mcp_tool(
    tool_id="graph.get_prenode",
    namespace="graph",
    classification="prenode_specific",
    signature=tool_signature(required_param("label", str)),
    description=(
        "Retrieve one pending prenode by its draft handle. The read includes "
        "its current hash and the latest critic judgment of the current "
        "target-revision (verdict, feedback, suggested diff); "
        "a judgment is marked lapsed, with what changed since, once the "
        "prenode or a node it depends on has changed in content, description, "
        "dependencies or paper references."
    ),
)
def graph_get_prenode(backend: Any, *, label: str) -> str:
    # A draft read is the author's per-prenode rework surface: attach the latest
    # closed-round critic judgment so the feedback arrives with the prenode it
    # addresses.
    record = backend.store.get_prenode(label)
    judgments = backend.store.latest_closed_judgments(
        [record.draft_handle], lapse_detail=True
    )
    return backend.formatting.format_prenode(
        record, judgments=judgments.get(record.draft_handle)
    )


@mcp_tool(
    tool_id="graph.get_prenode_queue",
    namespace="graph",
    classification="prenode_specific",
    signature=tool_signature(optional_param("include_resolved", bool, False)),
    description=(
        "List pending prenodes in recommended curation order with dependency "
        "readiness. An entry is tagged [APPROVED] when a critic has cleared it "
        "for curation at its current content, and carries a latest-verdict "
        "'needs rework' line per critic still objecting; both can appear "
        "together when critics disagree. A verdict cast before a change reads as "
        "lapsed and awaits a fresh one. "
        # The queue's sentence on the [REVIEW OFF] tag
        "While Critic review is off (workflow.max_rounds is 0) an entry of its "
        "target's current revision with no verdict standing at its current "
        "content is tagged [REVIEW OFF]: no verdict is needed to curate it. "
        "include_resolved=true appends resolved entries."
    ),
)
def graph_get_prenode_queue(backend: Any, *, include_resolved: bool = False) -> str:
    result = backend.navigation.get_prenode_queue(include_resolved=include_resolved)
    handles = [entry.draft_handle for entry in result]
    judgments = backend.store.latest_closed_judgments(handles, lapse_detail=True)
    # The tag follows the store's curation basis, the one the gate passes on.
    bases = backend.store.curation_bases(draft_handles=handles)
    return backend.formatting.format_prenode_queue(
        result,
        include_resolved=include_resolved,
        judgments=judgments,
        review_off={handle for handle, basis in bases.items() if basis == "review_off"},
    )


@mcp_tool(
    tool_id="graph.get_context",
    namespace="graph",
    classification="graph_walking",
    signature=tool_signature(required_param("label", str)),
    description=(
        "Retrieve a node's inherited context: cumulative variables and "
        "assumptions from its upstream cone, available upstream results, and "
        "variable-shadowing warnings."
    ),
)
def graph_get_context(backend: Any, *, label: str) -> str:
    result = backend.navigation.get_context(label)
    return backend.formatting.format_context(
        result, description_cap=_context_description_display_cap(backend)
    )


@mcp_tool(
    tool_id="graph.get_contexts",
    namespace="graph",
    classification="graph_walking",
    signature=tool_signature(required_param("labels", list[str])),
    description=(
        "Batch graph.get_context: labels is a list of stable-node labels; "
        "returns each inherited-context read in order. A label that does not "
        "resolve renders an error line for that item instead of failing the "
        "batch."
    ),
)
def graph_get_contexts(backend: Any, *, labels: list[str]) -> str:
    if not isinstance(labels, list) or not labels:
        raise ValidationError("labels must be a non-empty list of node labels.")
    sections: list[str] = []
    # One read, one set of upstream nodes: entry points into a connected graph
    # share most of their ancestry, and the batch rendered every shared node's
    # description once per label that reached it. The set travels across the
    # batch so a node renders in full the first time and as its label
    # afterwards, the way `graph.get_subgraph` treats a re-converged node.
    seen: set[str] = set()
    description_cap = _context_description_display_cap(backend)
    for label in labels:
        try:
            result = backend.navigation.get_context(str(label))
        except (NotFoundError, ValidationError) as exc:
            sections.append(str(exc))
            continue
        sections.append(
            backend.formatting.format_context(
                result, description_cap=description_cap, seen=seen
            )
        )
    return "\n\n".join(sections)


@mcp_tool(
    tool_id="graph.get_subgraph",
    namespace="graph",
    classification="graph_walking",
    signature=tool_signature(
        required_param("label", str),
        required_param("direction", Literal["upstream", "downstream"]),
        optional_param("depth", int | None),
    ),
    description=(
        "Walk a node's upstream or downstream cone. depth bounds the walk; "
        "omitted, the whole cone is walked. Cycle warnings are included."
    ),
)
def graph_get_subgraph(
    backend: Any,
    *,
    label: str,
    direction: Literal["upstream", "downstream"],
    depth: int | None = None,
) -> str:
    lines, cycle_warnings = backend.navigation.get_subgraph(
        label=label, direction=direction, depth=depth
    )
    return backend.formatting.format_subgraph(
        lines,
        label=label,
        direction=direction,
        cycle_warnings=cycle_warnings,
        description_cap=_subgraph_description_display_cap(backend),
    )


def _subgraph_description_display_cap(backend: Any) -> int:
    """Characters of description per ``graph.get_subgraph`` line (``summaries``)."""
    return _summaries_display_cap(backend, "subgraph_description_display_cap")


def _context_description_display_cap(backend: Any) -> int:
    """Characters of description per ``graph.get_context`` result line (``summaries``)."""
    return _summaries_display_cap(backend, "context_description_display_cap")


def _summaries_display_cap(backend: Any, key: str) -> int:
    """A ``summaries.*`` display cap, read at the tool layer like the
    nodes-by-status page size. A knob is user-editable JSON: anything but a
    positive integer falls back to the shipped default."""
    config = backend.store.load_config() if hasattr(backend.store, "load_config") else {}
    summaries = config.get("summaries") or {}
    cap = summaries.get(key)
    if isinstance(cap, int) and not isinstance(cap, bool) and cap > 0:
        return cap
    return DEFAULT_CONFIG["summaries"][key]


@mcp_tool(
    tool_id="graph.get_frontier",
    namespace="graph",
    classification="graph_walking",
    signature=tool_signature(
        required_param(
            "kind",
            Literal["leaves", "roots", "verification", "pending_closure", "review_blockers"],
        ),
    ),
    description=(
        "List frontier nodes by kind: leaves (no dependents), roots (no "
        "dependencies), verification (unreviewed provisional nodes whose "
        "dependencies are all verified/locked and unflagged — ready for a "
        "review pass), review_blockers (unreviewed provisional nodes blocking "
        "locally-reviewed dependents), pending_closure (locally-reviewed "
        "provisional nodes waiting on upstream closure)."
    ),
)
def graph_get_frontier(
    backend: Any,
    *,
    kind: Literal["leaves", "roots", "verification", "pending_closure", "review_blockers"],
) -> str:
    entries = backend.navigation.get_frontier(kind=kind)
    return backend.formatting.format_frontier(kind, entries)


@mcp_tool(
    tool_id="graph.get_neighborhood",
    namespace="graph",
    classification="graph_walking",
    signature=tool_signature(required_param("label", str)),
    description="Retrieve a node's direct dependencies and dependents.",
)
def graph_get_neighborhood(backend: Any, *, label: str) -> str:
    result = backend.navigation.get_neighborhood(label)
    return backend.formatting.format_neighborhood(result)


@mcp_tool(
    tool_id="graph.get_chain",
    namespace="graph",
    classification="graph_walking",
    signature=tool_signature(
        required_param("from_label", str),
        required_param("to_label", str),
    ),
    description=(
        "Find the dependency path between two nodes. from_label must be "
        "upstream of to_label; errors when no path exists."
    ),
)
def graph_get_chain(backend: Any, *, from_label: str, to_label: str) -> str:
    entries, cycle_warnings = backend.navigation.get_chain(from_label, to_label)
    return backend.formatting.format_chain(entries, cycle_warnings=cycle_warnings)


@mcp_tool(
    tool_id="graph.grep",
    namespace="graph",
    classification="graph_walking",
    signature=tool_signature(
        required_param("query", str),
        optional_param("base", str | None),
        optional_param("direction", Literal["upstream", "downstream"], "upstream"),
        optional_param("depth", int | None),
        optional_param("fields", list[_GREP_FIELD] | None),
    ),
    description=(
        "Substring-search node bodies. fields defaults to variables_introduced, "
        "variables_used, assumptions, and content (for label/tag/description "
        "matching use graph.search). base scopes the walk to that node AND its "
        "upstream or downstream cone, depth bounding the cone; omitted greps the "
        "whole graph."
    ),
)
def graph_grep(
    backend: Any,
    *,
    query: str,
    base: str | None = None,
    direction: Literal["upstream", "downstream"] = "upstream",
    depth: int | None = None,
    fields: list[_GREP_FIELD] | None = None,
) -> str:
    matches, cycle_warnings = backend.navigation.grep(
        query, base=base, direction=direction, depth=depth, fields=fields
    )
    return backend.formatting.format_grep_matches(
        matches, base=base, direction=direction, cycle_warnings=cycle_warnings
    )


@mcp_tool(
    tool_id="graph.get_flag_tips",
    namespace="graph",
    classification="graph_walking",
    signature=tool_signature(),
    description=(
        "List source-flagged tips (direct flags) oldest first, each with its flag reason "
        "and downstream-affected count; inherited flags collapse into their originating tip. "
        "A node flagged on its own merits stays its own tip even when a dependency is "
        "flagged. downstream_affected is the tip's blast radius: every flagged node "
        "reachable downstream of it, whether inherited from it or flagged in its own right."
    ),
)
def graph_get_flag_tips(backend: Any) -> str:
    tips = backend.store.list_flag_tips()
    return backend.formatting.format_flag_tips(tips)


@mcp_tool(
    tool_id="graph.search",
    namespace="graph",
    classification="graph_walking",
    signature=tool_signature(
        required_param("query", str),
        optional_param("scope", str, "all"),
        optional_param(
            "scope_direction", Literal["upstream", "downstream"], "upstream"
        ),
        optional_param("fields", list[_SEARCH_FIELD] | None),
        optional_param("limit", int, 20),
    ),
    description=(
        "Ranked search over stable nodes. By default query terms match label, "
        "tags, and description (weighted); 'cluster:<slug>' tokens in the query "
        "restrict results to that cluster's transitive members. scope=<label> "
        "restricts to that node's scope_direction cone (default scope 'all'). "
        "fields overrides the matched fields, choosing among label, tags, "
        "variables_introduced, description, variables_used, assumptions, and "
        "content. limit caps results. For substring search over node content, "
        "use graph.grep."
    ),
)
def graph_search(
    backend: Any,
    *,
    query: str,
    scope: str = "all",
    scope_direction: Literal["upstream", "downstream"] = "upstream",
    fields: list[_SEARCH_FIELD] | None = None,
    limit: int = 20,
) -> str:
    # Unsliced fetch so the render can distinguish a complete result from a
    # truncated one; the daemon /search endpoint keeps its plain sliced list.
    results = backend.search.search_graph(
        query=query,
        scope=scope,
        scope_direction=scope_direction,
        fields=fields,
        limit=None,
    )
    return backend.formatting.format_search_results(
        results[:limit], total=len(results)
    )


# --------------------------------------------------------------------------- #
# Write tools (classification: writeable_artifact, except prenode-specific). #
# --------------------------------------------------------------------------- #


def _write_under_binding(backend, resolved):
    return backend.live_brief_write(resolved[0]) if resolved else nullcontext()


def _refuse_mutation_after_report(
    backend: Any, subagent_session_id: str | None, *, tool_id: str
) -> tuple | None:
    """Refuse a graph mutation from a dispatch that has already filed its report.

    The report is what the Critic judges; a mutation after it lands would put
    content in front of the gate that no report covers. Scoped to **targeted**
    briefs by construction — ``_report_for_brief`` answers ``None`` for a
    targetless one, and the roles dispatched targetless are not parties to an
    adversarial loop.

    Best-effort on the binding: no active brief, no guard. A proposal is not a
    mutation and ``graph.propose_node_edit`` is deliberately not guarded.
    """
    resolved = backend.resolve_active_brief(subagent_session_id)
    if resolved is None:
        return
    brief = resolved[0]
    report = backend._report_for_brief(brief)
    if report is None:
        return resolved
    raise ValidationError(
        f"{tool_id} is refused: this dispatch already filed its report "
        f"({report.get('id')}). The report is what the Critic judges, so the "
        f"work it covers is closed. A further change needs a fresh dispatch."
    )


@mcp_tool(
    tool_id="graph.store_prenode",
    namespace="graph",
    classification="prenode_specific",
    signature=tool_signature(
        required_param("label_stem", str),
        required_param("description", str),
        required_param("content", str),
        optional_param("dependencies", list[str] | None),
        optional_param("paper_references", list[str] | None),
        optional_param("provenance_report_id", str | None),
        optional_param("subagent_session_id", str | None),
    ),
    description=(
        "Create or re-emit a prenode on the curation queue. label_stem names the minted "
        "draft handle. description is a one-line summary; content carries the "
        "full result. dependencies name the stable nodes or draft handles the "
        "result relies on. paper_references entries use "
        "paperKEY:fileName:lineNumber:eqLabel, "
        "read left to right — the first line-shaped field after a key and a "
        "file is the line — so paperKEY may contain colons (INSPIRE texkeys, "
        "e.g. Callebaut:2025uye) and eqLabel may be a bare number; "
        "fileName is the file's path inside the paper's source tree (main.tex, "
        "not source/main.tex); "
        "eqLabel is the bare label exactly as the source writes it — the braced "
        "argument of \\label{…} (eq:metrf), or the harvmac \\eqn\\ name "
        "(metrf) — the same string lit.resolve_equation accepts and returns; "
        "malformed entries warn rather than reject. provenance_report_id links "
        "the comm.write_report row that emitted the result. "
        "Re-emitting an approved prenode with a substantive change returns it to "
        "the Critic. Refused after this dispatch's report has been written. "
        "subagent_session_id is harness-filled; leave it unset."
    ),
)
@envelope_domain_errors(formatter="format_store_prenode")
def graph_store_prenode(
    backend: Any,
    *,
    label_stem: str,
    description: str,
    content: str,
    dependencies: list[str] | None = None,
    paper_references: list[str] | None = None,
    provenance_report_id: str | None = None,
    subagent_session_id: str | None = None,
) -> str:
    # Workflow target attribution is derived from the active brief (the
    # agent never passes target_id), mirroring comm.write_report. Every prenode
    # belongs to a target, so a call with no brief in hand — or under a brief
    # dispatched for no target — has none to record and is refused. The brief's
    # target-revision is snapshotted alongside the target so the prenode records
    # which loop produced it (the revision guard cross-checks both at report
    # back-link time).
    resolved = _refuse_mutation_after_report(
        backend, subagent_session_id, tool_id="graph.store_prenode"
    )
    active_brief = resolved[0] if resolved is not None else None
    binding_session_id = resolved[1] if resolved is not None else None
    # The harness-injected id only: the sequential path's ``seq:`` binding id is
    # an artifact-bucket key, not a session row the change_log can reference.
    log_session_id = (
        binding_session_id
        if resolved is not None and resolved[2] == "1"
        else None
    )
    target_id = _require_brief_target(active_brief, "graph.store_prenode")
    revision = active_brief.get("revision") if active_brief else None
    # The brief's role_set is the emitting author's loop owner: store_prenode
    # rejects a re-emission onto a prenode owned by a different role_set.
    # Derived from the active brief, never agent-supplied, like
    # target_id/revision.
    role_set = active_brief.get("role_set") if active_brief else None
    with _write_under_binding(backend, resolved):
        result = backend.store.store_prenode(
            label_stem=label_stem,
            description=description,
            content=content,
            dependencies=dependencies,
            paper_references=paper_references,
            provenance_report_id=provenance_report_id,
            target=target_id,
            revision=revision,
            role_set=role_set,
            brief=active_brief, carries_loop=backend.prenode_authority(),
            session_id=log_session_id,
        )
        # Record the prenode as a session artifact so the subagent's eventual
        # ``comm.write_report`` can list it (artifacts include prenodes).
        # The bucket is keyed on the per-dispatch
        # binding id — the injected subagent id or the sequential ``seq:``
        # id — so only this dispatch's own report can drain it. With no binding,
        # fall back to the injected id (its later get_brief binds the same key);
        # with neither there is no dispatch to attribute the record to, and a
        # shared grave bucket would cross-attribute it into the next id-less
        # dispatch's report — so nothing is recorded.
        artifact_bucket = binding_session_id or subagent_session_id
        if (
            result.draft is not None
            and result.draft.draft_handle
            and artifact_bucket is not None
        ):
            backend.store.record_session_artifact(
                subagent_session_id=artifact_bucket,
                artifact_kind="prenode",
                artifact_ref=result.draft.draft_handle,
            )
    return backend.formatting.format_store_prenode(result)


@mcp_tool(
    tool_id="graph.delete_prenode",
    namespace="graph",
    classification="prenode_specific",
    signature=tool_signature(
        required_param("label", str),
        optional_param("note", str | None),
        optional_param("subagent_session_id", str | None),
    ),
    description=(
        "Delete one of your own prenodes from the curation queue — a dead "
        "branch or a superseded emission. label is the draft handle. Your review "
        "loop may delete the open prenodes it can revise; on a dispatch with no "
        "target, only the prenodes you "
        "emitted this dispatch. The prenode leaves the queue and stops gating "
        "the target's completion; the critic judgments it earned are kept. "
        "note records why you dropped it. "
        "subagent_session_id is harness-filled; leave it unset."
    ),
)
@envelope_domain_errors(formatter="format_delete_prenode")
def graph_delete_prenode(
    backend: Any,
    *,
    label: str,
    note: str | None = None,
    subagent_session_id: str | None = None,
) -> str:
    # Targeted deletion checks the same ownership as re-emission. The
    # targetless path falls back to the
    # per-dispatch bucket ``store_prenode`` records its emission artifact
    # under: the binding id, else the injected id.
    resolved = _refuse_mutation_after_report(
        backend, subagent_session_id, tool_id="graph.delete_prenode"
    )
    active_brief = resolved[0] if resolved is not None else None
    binding_session_id = resolved[1] if resolved is not None else None
    result = backend.store.delete_prenode(
        draft_handle=label,
        session_key=binding_session_id or subagent_session_id,
        target_id=active_brief.get("target_id") if active_brief else None,
        brief=active_brief, carries_loop=backend.prenode_authority(),
        note=note,
    )
    return backend.formatting.format_delete_prenode(result)


@mcp_tool(
    tool_id="graph.get_my_prenodes",
    namespace="graph",
    classification="prenode_specific",
    signature=tool_signature(
        optional_param("subagent_session_id", str | None),
    ),
    description=(
        "List your target's prenodes that are still on the curation queue, "
        "whichever round emitted them, each with the latest critic verdict of "
        "the current target-revision on it and its current hash — the worklist "
        "you must leave in a state you stand by. On a "
        "dispatch with no target, lists the prenodes you emitted this dispatch. "
        "subagent_session_id is harness-filled; leave it unset."
    ),
)
def graph_get_my_prenodes(
    backend: Any,
    *,
    subagent_session_id: str | None = None,
) -> str:
    resolved = backend.resolve_active_brief(subagent_session_id)
    active_brief = resolved[0] if resolved is not None else None
    binding_session_id = resolved[1] if resolved is not None else None
    records = backend.store.list_my_prenodes(
        session_key=binding_session_id or subagent_session_id,
        target_id=active_brief.get("target_id") if active_brief else None,
    )
    # The worklist carries each prenode's standing verdict, so the author sees
    # what the loop still holds against it without a per-prenode read.
    judgments = backend.store.latest_closed_judgments(
        [record.draft_handle for record in records], lapse_detail=True
    )
    return backend.formatting.format_my_prenodes(records, judgments=judgments)


@mcp_tool(
    tool_id="graph.store_prenodes_batch",
    namespace="graph",
    classification="prenode_specific",
    signature=tool_signature(
        required_param("prenodes", list[dict[str, Any]]),
        optional_param("subagent_session_id", str | None),
    ),
    description=(
        "Batch graph.store_prenode: prenodes is a list of store_prenode "
        "parameter objects (same fields, same paper_references format). "
        "Prefer one batch call over consecutive store_prenode calls when "
        "emitting several results. Items apply in order; a failing item "
        "stops the batch with earlier items already stored. "
        "subagent_session_id is harness-filled; leave it unset."
    ),
)
@envelope_domain_errors(formatter="format_store_prenodes_batch")
def graph_store_prenodes_batch(
    backend: Any,
    *,
    prenodes: list[dict[str, Any]],
    subagent_session_id: str | None = None,
) -> str:
    resolved = _refuse_mutation_after_report(
        backend, subagent_session_id, tool_id="graph.store_prenodes_batch"
    )
    if not isinstance(prenodes, list) or not prenodes:
        raise ValidationError(
            "prenodes must be a non-empty list of store_prenode parameter objects."
        )
    allowed = {
        "label_stem",
        "description",
        "content",
        "dependencies",
        "paper_references",
        "provenance_report_id",
    }
    required = {"label_stem", "description", "content"}
    for index, item in enumerate(prenodes):
        if not isinstance(item, dict):
            raise ValidationError(f"prenodes[{index}] must be an object.")
        unknown = set(item) - allowed
        if unknown:
            raise ValidationError(
                f"prenodes[{index}] has unsupported fields: {sorted(unknown)}."
            )
        missing = required - set(item)
        if missing:
            raise ValidationError(
                f"prenodes[{index}] is missing required fields: {sorted(missing)}."
            )
    # One brief resolution for the whole batch — every item is emitted under
    # the same dispatch, exactly as consecutive store_prenode calls would be.
    active_brief = resolved[0] if resolved is not None else None
    binding_session_id = resolved[1] if resolved is not None else None
    # The harness-injected id only: the sequential path's ``seq:`` binding id is
    # an artifact-bucket key, not a session row the change_log can reference.
    log_session_id = (
        binding_session_id
        if resolved is not None and resolved[2] == "1"
        else None
    )
    target_id = _require_brief_target(active_brief, "graph.store_prenodes_batch")
    revision = active_brief.get("revision") if active_brief else None
    role_set = active_brief.get("role_set") if active_brief else None
    artifact_bucket = binding_session_id or subagent_session_id
    results = []
    stored_handles: list[str] = []
    failure = None
    with backend.live_brief_write(active_brief) as conn:
        carries = backend.prenode_authority()
        for item in prenodes:
            conn.execute("SAVEPOINT prenode_item")
            try:
                result = backend.store.store_prenode(
                    label_stem=item["label_stem"],
                    description=item["description"],
                    content=item["content"],
                    dependencies=item.get("dependencies"),
                    paper_references=item.get("paper_references"),
                    provenance_report_id=item.get("provenance_report_id"),
                    target=target_id,
                    revision=revision,
                    role_set=role_set,
                    brief=active_brief, carries_loop=carries,
                    session_id=log_session_id,
                )
                if (
                    result.draft is not None
                    and result.draft.draft_handle
                    and artifact_bucket is not None
                ):
                    backend.store.record_session_artifact(
                        subagent_session_id=artifact_bucket,
                        artifact_kind="prenode",
                        artifact_ref=result.draft.draft_handle,
                    )
            except OpenPhysicsError as exc:
                conn.execute("ROLLBACK TO prenode_item")
                conn.execute("RELEASE prenode_item")
                if not stored_handles:
                    raise
                failure = type(exc)(
                    f"{exc}\n    Already stored: {', '.join(stored_handles)}. "
                    f"Resubmit from the failing item onward."
                )
                break
            conn.execute("RELEASE prenode_item")
            results.append(result)
            if result.draft is not None and result.draft.draft_handle:
                stored_handles.append(result.draft.draft_handle)
    if failure:
        raise failure
    return backend.formatting.format_store_prenodes_batch(results)


@mcp_tool(
    tool_id="graph.store_node",
    namespace="graph",
    classification="writeable_artifact",
    signature=tool_signature(
        required_param("label", str),
        optional_param("description", str | None),
        optional_param("content", str | None),
        optional_param("variables_introduced", list[str] | None),
        optional_param("variables_used", list[str] | None),
        optional_param("assumptions", list[str] | None),
        optional_param("dependencies", list[str] | None),
        optional_param("tags", list[str] | None),
        optional_param("paper_references", list[str] | None),
        optional_param("draft_handle", str | None),
        optional_param("may_update", bool | None),
        optional_param("subagent_session_id", str | None),
    ),
    description=(
        "Create a stable node by label — or, with may_update: true, update the "
        "existing one (an omitted field keeps its value; without may_update an "
        "existing label is refused, so a collision never silently overwrites). "
        "content is the TeX-backed "
        "body. variables_introduced, variables_used, and assumptions declare "
        "the node's scope contributions. dependencies name the upstream nodes "
        "it relies on. paper_references entries use "
        "paperKEY:fileName:lineNumber:eqLabel "
        "(paperKEY may contain colons, and eqLabel may be a bare number; "
        "fileName is the file's path inside the paper's source tree — main.tex, "
        "not source/main.tex; "
        "eqLabel is the bare label exactly as the source writes it — the braced "
        "argument of \\label{…} (eq:metrf), or the harvmac \\eqn\\ name "
        "(metrf) — the same string lit.resolve_equation accepts and returns; "
        "malformed entries warn rather than reject). Creating a node needs "
        "draft_handle, the draft handle of the Stage it curates; the node "
        "inherits that Stage's target and revision. Finalize with "
        "graph.mark_draft_resolved. "
        # The sentence on a resolved draft's handle.
        "Naming the handle of a draft already resolved records the node as one "
        "more product of that Stage, a repair's replacement. "
        "Promoting into an existing node is an "
        "update and needs may_update: true. A new node needs "
        "variables_introduced, variables_used, and assumptions — pass [] when "
        "there are none. "
        "A verified node is read-only to agents unless the project allows "
        "agent node edits, or the node is flagged and flag repair mode is on; "
        "otherwise use graph.propose_node_edit. "
        "subagent_session_id is harness-filled; leave it unset."
    ),
)
@envelope_domain_errors(formatter="format_store_node")
def graph_store_node(
    backend: Any,
    *,
    label: str,
    description: str | None = None,
    content: str | None = None,
    variables_introduced: list[str] | None = None,
    variables_used: list[str] | None = None,
    assumptions: list[str] | None = None,
    dependencies: list[str] | None = None,
    tags: list[str] | None = None,
    paper_references: list[str] | None = None,
    draft_handle: str | None = None,
    may_update: bool | None = None,
    subagent_session_id: str | None = None,
) -> str:
    resolved = _refuse_mutation_after_report(
        backend, subagent_session_id, tool_id="graph.store_node"
    )
    with _write_under_binding(backend, resolved):
        result = backend.store.store_node(
            label=label,
            description=description,
            content=content,
            variables_introduced=variables_introduced,
            variables_used=variables_used,
            assumptions=assumptions,
            dependencies=dependencies,
            tags=tags,
            paper_references=paper_references,
            draft_handle=draft_handle,
            may_update=may_update,
        )
    return backend.formatting.format_store_node(result)


@mcp_tool(
    tool_id="graph.store_nodes_batch",
    namespace="graph",
    classification="writeable_artifact",
    signature=tool_signature(
        required_param("nodes", list[dict[str, Any]]),
        optional_param("subagent_session_id", str | None),
    ),
    description=(
        "Batch graph.store_node: nodes is a list of store_node parameter "
        "objects (same fields, same rules, same paper_references format). An "
        "item creating a node needs the draft_handle of the Stage it curates. The "
        "human-only notes field is rejected. An item whose label already exists "
        "is refused unless it carries may_update: true — an update is "
        "deliberate, never accidental. Items may name other items' labels "
        "as dependencies in any order — the server stores dependencies-first. "
        "Each item lands independently: a failing item is reported with its "
        "reason, an item depending on a failed item is skipped naming that "
        "item, and everything else stores. Fix the failed items and resubmit "
        "these together with the skipped items. A new node needs "
        "variables_introduced, variables_used, and assumptions — pass [] when "
        "there are none. "
        "subagent_session_id is harness-filled; leave it unset."
    ),
)
@envelope_domain_errors(formatter="format_store_nodes_batch")
def graph_store_nodes_batch(
    backend: Any,
    *,
    nodes: list[dict[str, Any]],
    subagent_session_id: str | None = None,
) -> str:
    resolved = _refuse_mutation_after_report(
        backend, subagent_session_id, tool_id="graph.store_nodes_batch"
    )
    if any(isinstance(node, dict) and "notes" in node for node in nodes):
        raise ValidationError(
            "notes are human-only and not writable through the MCP tool surface."
        )
    # Each item is splatted into the store writer, where an unknown or missing
    # key would surface as a raw TypeError outside the error envelope. The
    # allowed set is store_node's own parameters less the human-only `notes`
    # the check above owns; what a *new* node additionally requires (the three
    # list fields) stays the store's business, so an update item that names only
    # what it changes still passes here.
    allowed = {
        "label",
        "description",
        "content",
        "status",
        "dependencies",
        "tags",
        "variables_introduced",
        "variables_used",
        "assumptions",
        "paper_references",
        "draft_handle",
        "may_update",
    }
    for index, item in enumerate(nodes):
        if not isinstance(item, dict):
            raise ValidationError(f"nodes[{index}] must be an object.")
        unknown = set(item) - allowed
        if unknown:
            raise ValidationError(
                f"nodes[{index}] has unsupported fields: {sorted(unknown)}. "
                f"Accepted: {sorted(allowed)}."
            )
        if "label" not in item:
            raise ValidationError(f"nodes[{index}] is missing required fields: ['label'].")
    with _write_under_binding(backend, resolved):
        result = backend.store.store_nodes_batch(nodes)
    return backend.formatting.format_store_nodes_batch(result)


@mcp_tool(
    tool_id="graph.mark_draft_resolved",
    namespace="graph",
    classification="prenode_specific",
    signature=tool_signature(
        required_param("draft_handle", str),
        required_param("resolution_state", Literal["resolved", "abandoned"]),
        optional_param("note", str | None),
        optional_param("subagent_session_id", str | None),
    ),
    description=(
        "Finalize a draft prenode. resolution_state is 'resolved' or "
        "'abandoned'; for 'resolved', first create the stable node(s) via "
        "store_node(draft_handle=...) — this call validates them and flips the "
        "state. note records the resolution rationale. "
        "subagent_session_id is harness-filled; leave it unset."
    ),
)
@envelope_domain_errors(formatter="format_mark_draft_resolved")
def graph_mark_draft_resolved(
    backend: Any,
    *,
    draft_handle: str,
    resolution_state: Literal["resolved", "abandoned"],
    note: str | None = None,
    subagent_session_id: str | None = None,
) -> str:
    resolved = _refuse_mutation_after_report(
        backend, subagent_session_id, tool_id="graph.mark_draft_resolved"
    )
    with _write_under_binding(backend, resolved):
        result = backend.store.mark_draft_resolved(
            draft_handle=draft_handle,
            resolution_state=resolution_state,
            note=note,
        )
    return backend.formatting.format_mark_draft_resolved(result)


@mcp_tool(
    tool_id="graph.judge_node",
    namespace="graph",
    classification="writeable_artifact",
    signature=tool_signature(
        required_param("label", str),
        required_param("verdict", str),
        required_param("feedback", str),
        optional_param("suggested_diff", str | None),
        optional_param("subagent_session_id", str | None),
    ),
    description=(
        f"Append one review verdict row for a stable node ({VERDICT.choices()}). "
        "The system derives the node's state from the verdict against the "
        "workflow.review_threshold setting: strictly below the threshold "
        "records the local review pass (promotion to verified follows on "
        "dependency closure), at or above it flags the node with the feedback "
        "as the flag reason. The user reads that flag, and stable dependents "
        "derive inheritance from their nearest own-flagged ancestor. Open the "
        "feedback with one or two plain sentences naming the defect and what "
        "it puts at risk, then the technical detail after some line breaks. "
        "A below-threshold verdict can clear the node's own flag when agent flag clearing "
        "is enabled. While clearing is disabled, that review stands as a clear suggestion for "
        "the current own flag. Inherited flags follow their upstream sources. "
        "subagent_session_id is harness-filled; leave it unset."
    ),
)
@envelope_domain_errors(formatter="format_judge_node")
def graph_judge_node(
    backend: Any,
    *,
    label: str,
    verdict: str,
    feedback: str,
    suggested_diff: str | None = None,
    subagent_session_id: str | None = None,
) -> str:
    # The judging role-set is derived from the active brief when one binds this
    # dispatch (mirroring comm.judge_prenode); a brief-less caller (e.g. a main
    # agent) records with no role_set. The Layer-1 binding id doubles as the
    # change-log session stamp, exactly as _ResolvedBrief.stamp_session_id does.
    resolved = backend.resolve_active_brief(subagent_session_id)
    brief = resolved[0] if resolved is not None else None
    binding_session_id = resolved[1] if resolved is not None else None
    layer = resolved[2] if resolved is not None else None
    with _write_under_binding(backend, resolved):
        result = backend.store.judge_node(
            label=label,
            verdict=verdict,
            feedback=feedback,
            suggested_diff=suggested_diff,
            role_set=brief.get("role_set") if brief else None,
            session_id=binding_session_id if layer == "1" else None,
        )
        if binding_session_id is not None:
            # Keyed on the per-dispatch binding id so only this dispatch's own
            # report can drain it.
            backend.store.record_session_artifact(
                subagent_session_id=binding_session_id,
                artifact_kind="judgment",
                artifact_ref=str(result["judgment_id"]),
            )
    # Advisory crawl continuation, computed after the judgment (and its
    # artifact record) land so the suggestion reflects the state this verdict
    # just created — a flag prunes the pool, a pass extends it — and so the
    # fresh judgment is in the caller's recency set.
    result["suggested_next"] = backend.store.suggest_next_review_node(
        session_key=binding_session_id
    )
    return backend.formatting.format_judge_node(result)


@mcp_tool(
    tool_id="graph.delete_node",
    namespace="graph",
    classification="writeable_artifact",
    signature=tool_signature(
        required_param("label", str),
        optional_param("repair", bool, False),
        optional_param("dry_run", bool, False),
        optional_param("subagent_session_id", str | None),
    ),
    description=(
        # Graph.delete_node's description.
        "Delete a node. A node that other nodes declare as a dependency needs "
        "repair=true: each loses that dependency, the graph nodes among them "
        "lose their review pass and receive an own flag if they lack one. "
        "Nodes directly below them also lose their review pass. Verified nodes "
        "at or below them return to provisional. Without repair=true the refusal "
        "names the dependents. repair=true, and the deletion of a "
        "verified node, require the project to allow agent node edits "
        "(workflow.auto_node_edits). A locked node is not deleted, and neither "
        "is a node that a locked node depends on: the user unlocks the locked "
        "node first. subagent_session_id is harness-filled; leave it unset."
    ),
)
@envelope_domain_errors(formatter="format_delete_node")
def graph_delete_node(
    backend: Any,
    *,
    label: str,
    repair: bool = False,
    dry_run: bool = False,
    subagent_session_id: str | None = None,
) -> str:
    # The delete surface's preview is the route's alone. The argument is
    # declared so that a call carrying it is refused here: one the tool did not
    # declare would be dropped before the handler, and the call would delete.
    if dry_run:
        # The tool's refusal of dry_run.
        raise ValidationError(
            "graph.delete_node takes no dry run: call it without repair, and the "
            "refusal names what depends on the node."
        )
    resolved = _refuse_mutation_after_report(
        backend, subagent_session_id, tool_id="graph.delete_node"
    )
    with _write_under_binding(backend, resolved):
        result = backend.store.delete_node(label=label, repair=repair)
    return backend.formatting.format_delete_node(result)


@mcp_tool(
    tool_id="graph.flag_node",
    namespace="graph",
    classification="writeable_artifact",
    signature=tool_signature(
        required_param("label", str),
        required_param("verdict", str),
        required_param("feedback", str),
        optional_param("suggested_diff", str | None),
        optional_param("subagent_session_id", str | None),
    ),
    description=(
        "Flag a stable node for a defect noticed outside normal review channels. "
        "You are required to read the `openphysics-raise-flag` skill before calling. "
        "`subagent_session_id` is harness-filled; leave it unset. Valid `verdict` "
        f"contents are ({VERDICT.choices()})."
    ),
)
@envelope_domain_errors(formatter="format_flag_node")
def graph_flag_node(
    backend: Any,
    *,
    label: str,
    verdict: str,
    feedback: str,
    suggested_diff: str | None = None,
    subagent_session_id: str | None = None,
) -> str:
    # An incidental verdict runs the same store derivation as `judge_node`, so
    # the flag it raises is the same flag — judgment-linked, cascading, and
    # resolvable by every read of "the judgment behind this flag". `origin`
    # carries the difference the derivation branches on below the threshold.
    # Role attribution comes from the active brief exactly as it does there.
    resolved = backend.resolve_active_brief(subagent_session_id)
    brief = resolved[0] if resolved is not None else None
    binding_session_id = resolved[1] if resolved is not None else None
    layer = resolved[2] if resolved is not None else None
    with _write_under_binding(backend, resolved):
        result = backend.store.judge_node(
            label=label,
            verdict=verdict,
            feedback=feedback,
            suggested_diff=suggested_diff,
            role_set=brief.get("role_set") if brief else None,
            origin="incidental",
            session_id=binding_session_id if layer == "1" else None,
        )
    return backend.formatting.format_flag_node(result)


@mcp_tool(
    tool_id="graph.unflag_node",
    namespace="graph",
    classification="writeable_artifact",
    signature=tool_signature(
        required_param("label", str),
        optional_param("flag_token", str | None),
        optional_param("subagent_session_id", str | None),
    ),
    description=(
        "Clear a node's own flag. Pass flag_token to clear only the concern "
        "you reviewed. An inherited flag must be addressed at its source. "
        "Requires the auto_flag_clearing setting or workflow.full_auto."
    ),
)
@envelope_domain_errors(formatter="format_unflag_node")
def graph_unflag_node(
    backend: Any, *, label: str, flag_token: str | None = None,
    subagent_session_id: str | None = None,
) -> str:
    resolved = backend.resolve_active_brief(subagent_session_id)
    with _write_under_binding(backend, resolved):
        result = backend.store.flag_node(label=label, flagged=False, flag_token=flag_token)
    return backend.formatting.format_unflag_node(result)


@mcp_tool(
    tool_id="graph.propose_node_edit",
    namespace="graph",
    classification="writeable_artifact",
    signature=tool_signature(
        required_param("label", str),
        optional_param("content", str | None),
        optional_param("description", str | None),
        optional_param("dependencies", list[str] | None),
        optional_param("variables_introduced", list[str] | None),
        optional_param("variables_used", list[str] | None),
        optional_param("assumptions", list[str] | None),
        required_param("rationale", str),
        optional_param("subagent_session_id", str | None),
    ),
    description=(
        "Propose an edit to a stable node or a prenode (`draft:` handle) for "
        "the user to review. Nothing is written to the subject: the user reads "
        "the diff and accepts or rejects, so no flag and no flag repair mode "
        "are needed. Propose at least one field, each carrying its full "
        "replacement value; an omitted field is left alone and a supplied "
        "collection "
        "replaces the whole collection. `rationale` states why the edit is "
        "right — the user reads it beside the diff. A prenode subject accepts "
        "`content` and `description` only. `subagent_session_id` is "
        "harness-filled; leave it unset."
    ),
)
@envelope_domain_errors(formatter="format_propose_node_edit")
def graph_propose_node_edit(
    backend: Any,
    *,
    label: str,
    rationale: str,
    content: str | None = None,
    description: str | None = None,
    dependencies: list[str] | None = None,
    variables_introduced: list[str] | None = None,
    variables_used: list[str] | None = None,
    assumptions: list[str] | None = None,
    subagent_session_id: str | None = None,
) -> str:
    # The proposer is the dispatched role-set when a brief binds, so the audit
    # row the accept writes names who asked for the edit; a main-thread or
    # unbound call is plain `agent`. Resolved exactly as `graph.flag_node`
    # resolves its role attribution.
    resolved = backend.resolve_active_brief(subagent_session_id)
    brief = resolved[0] if resolved is not None else None
    role_set = brief.get("role_set") if brief else None
    with _write_under_binding(backend, resolved):
        result = backend.store.propose_node_edit(
            label=label,
            content=content,
            description=description,
            dependencies=dependencies,
            variables_introduced=variables_introduced,
            variables_used=variables_used,
            assumptions=assumptions,
            rationale=rationale,
            proposer=role_set,
        )
    return backend.formatting.format_propose_node_edit(result)
