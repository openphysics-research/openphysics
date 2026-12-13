"""Canonical list of MCP tools the Layer-1 PreToolUse hook injects
``subagent_session_id`` into.

These are exactly the tools whose handlers derive workflow attribution from the
active brief keyed by ``subagent_session_id`` (``hooks/pre_call.py`` injects the
id; the tool resolves the brief from it to fill ``target_id`` / ``revision`` /
``role_set``). The hook body is tool-agnostic — the harness PreToolUse *matcher*
is the sole gate on which tools receive the injection — so every harness's
matcher comes from this one list: ``codex_hooks_settings`` and
``claude_code/hooks_settings`` build their ``_PRE_TOOL_USE_MATCHER`` from it, and
the OpenCode plugin shim (a static ``.ts`` file, which cannot read Python)
carries the names literally, and ``tests/unit/hooks/test_opencode_shim.py``
holds its two sets equal to these two constants rendered through
:func:`opencode_tool_name`. The provider-readiness contract test
pins the list against the live MCP registry (every tool declaring a
``subagent_session_id`` param must appear here). One source of truth closes the
drift that silently dropped ``graph.store_prenode`` from the matcher and left every
prenode unattributed.

This module imports nothing from ``openphysics.mcp`` on purpose: the provider
hook-settings modules import it at module load, and pulling the registry in here
would reintroduce the documented ``providers ↔ mcp.server`` import cycle. The
canonical list is therefore an explicit, ordered constant (ordering fixed so the
rendered config is byte-stable across re-composes); the registry cross-check lives
in the contract test.
"""

from __future__ import annotations

import re
from bisect import bisect_left, bisect_right
from datetime import datetime, timedelta
from typing import Any, Callable, Sequence

# Every tool here declares an ``optional_param("subagent_session_id", ...)``. The
# contract test asserts this set equals the registry-derived set, so a future tool
# that consumes the id fails the build until it is added here (which auto-updates
# both provider matchers). Order is fixed for idempotent config re-render.
ATTRIBUTION_TOOL_IDS: tuple[str, ...] = (
    "comm.get_brief",
    "comm.write_report",
    "comm.judge_prenode",
    "comm.judge_file",
    "comm.judge_target_completion",
    "comm.get_judgments",
    "graph.store_prenode",
    "graph.store_prenodes_batch",
    "graph.delete_prenode",
    "graph.get_my_prenodes",
    "graph.judge_node",
    "graph.flag_node",
    "graph.unflag_node",
    "graph.propose_node_edit",
    # Stable-graph writes check whether the active dispatch has closed or retired.
    "graph.store_node",
    "graph.store_nodes_batch",
    "graph.delete_node",
    "graph.mark_draft_resolved",
    "workflow.record_papercut",
)

# Tools the hook injects the calling thread's own ``session_id`` into for
# serve-cursor identity. Distinct from the
# attribution list because the injected parameter differs: these tools key
# daemon-held per-session serve state, not the active-brief slot. The hook
# picks the parameter name by which list the wire name matched.
SESSION_IDENTITY_TOOL_IDS: tuple[str, ...] = ("workflow.get_status",)

# The tools a `change_log` row can have come from: those whose handler reaches a
# store method that APPENDS a `change_log` row (`_log_change`,
# `_log_target_change`, `_log_config_change`). Derived by reading each
# registered tool's handler down to the store method it reaches — the registry's
# `classification` is by domain and mixes reads with writes, so it cannot supply
# this, and a tool's name does not either: `comm.write_brief` writes no row of
# its own but advances its target, and `workflow.get_status` reconciles the
# dispatch queue on the orchestrator's serve, so both append target-lifecycle
# rows. Refining an existing row is not appending one: the transcript watcher's
# own `apply_change_attributions` UPDATE is not a write for this purpose.
#
# The change-attribution matchers admit only calls to these tools as candidates
# for a row. A read can never have produced a row, so scoring one against it is
# never right; the honest answer for a row with no write candidate is
# `unattributed`.
CHANGE_WRITE_TOOL_IDS: tuple[str, ...] = (
    # Target lifecycle: the brief write advances `ready → queued → inflight`.
    "comm.write_brief",
    # The judgment tools append the judgment row; `comm.write_report`
    # back-fills `provenance_report_id` onto the round's prenodes.
    "comm.judge_file",
    "comm.judge_prenode",
    "comm.judge_target_completion",
    "comm.write_report",
    "graph.delete_node",
    "graph.delete_prenode",
    # Both judgment surfaces run the same store derivation, which records the
    # judgment and may flag and cascade.
    "graph.flag_node",
    "graph.judge_node",
    "graph.mark_draft_resolved",
    # The proposal itself is a row, even though the subject is untouched.
    "graph.propose_node_edit",
    "graph.store_node",
    "graph.store_nodes_batch",
    "graph.store_prenode",
    "graph.store_prenodes_batch",
    "graph.unflag_node",
    # Each of these upserts the paper row through the catalog, audited as a
    # `paper` change row: registration, the fetch's own registration, the
    # auto-fetch behind a PDF extraction, and the equation index's status write.
    "lit.extract_pdf_text",
    "lit.fetch_paper",
    "lit.register_papers",
    "lit.resolve_equation",
    "lit.update_paper",
    # A config write applies or stages, and both are audited.
    "setting.set_config",
    "target.accept_blocked",
    "target.accept_incomplete",
    "target.complete",
    "target.propose",
    "target.resume",
    "target.transition",
    "target.update_target",
    # The orchestrator's serve reconciles queued and inflight targets ahead of
    # the list it reads, so a dispatch-queue row can be this call's own.
    "workflow.get_status",
)

# Every other registered tool: it reaches no `change_log` append, so a row it
# names is a coincidence of labels rather than evidence. Hand-authored beside
# the write list because this module imports nothing from `openphysics.mcp`
# (see the module docstring); the contract test holds the two disjoint and their
# union equal to the registry, so a newly registered tool fails until it is
# classified here.
CHANGE_NON_WRITE_TOOL_IDS: tuple[str, ...] = (
    # A CAS evaluation and a LaTeX compile never write graph state; computational
    # provenance is the transcript watcher's passive channel.
    "cap.latex.compile",
    "cap.latex.new_document",
    "cap.maple.evaluate",
    "cap.maple.list_libraries",
    "cap.maple.run_script",
    "cap.mathematica.evaluate",
    "cap.mathematica.list_libraries",
    "cap.mathematica.run_script",
    # Cluster state is a derived discovery map in its own tables; no audit row.
    "cluster.delete_cluster",
    "cluster.get_cluster",
    "cluster.get_index",
    "cluster.store_cluster",
    # `communications` rows are not audited in `change_log`, so the brief and
    # report reads, the relay pair and the dismissal append nothing.
    "comm.dismiss_report",
    "comm.get_brief",
    "comm.get_judgments",
    "comm.get_latest_relay",
    "comm.get_report",
    "comm.search",
    "comm.write_relay",
    "graph.get_chain",
    "graph.get_context",
    "graph.get_contexts",
    "graph.get_flag_tips",
    "graph.get_frontier",
    "graph.get_index",
    "graph.get_my_prenodes",
    "graph.get_neighborhood",
    "graph.get_node",
    "graph.get_nodes",
    "graph.get_nodes_by_status",
    "graph.get_prenode",
    "graph.get_prenode_queue",
    "graph.get_recent",
    "graph.get_subgraph",
    "graph.get_topology",
    "graph.grep",
    "graph.search",
    # Project guidance is its own table, unaudited here.
    "guidance.get_guidance",
    "guidance.propose",
    # Every literature read: a search, a citation-graph walk and a catalog read
    # register nothing.
    "lit.check_citations",
    "lit.check_literature_consistency",
    "lit.find_papers_cited_by_all",
    "lit.find_papers_citing_all",
    "lit.get_citations",
    "lit.get_paper_metadata",
    "lit.get_references",
    "lit.list_papers",
    "lit.search_arxiv",
    "lit.search_inspire",
    "lit.search_scholar",
    "setting.get_config",
    "setting.get_wizard_state",
    # The sharing reads: history inspection and Diff write nothing.
    "share.diff",
    "share.get_checkpoint",
    "share.inspect",
    "share.list_checkpoints",
    "share.list_contents",
    "share.list_origins",
    "target.get_target",
    "target.list_targets",
    # The workflow reads are advisory and observational; the papercut append
    # goes to a log file and never reaches the database.
    "workflow.get_changes",
    "workflow.get_readiness",
    "workflow.get_staff_roster",
    "workflow.get_turn_diff",
    "workflow.get_turn_log",
    "workflow.get_turn_status",
    "workflow.record_papercut",
)

#: How far a candidate call may sit from a change row's timestamp and still be
#: that row's writer. A row that reached the matcher was written by the tool
#: call that produced it, so a legitimate candidate lies within that call's own
#: duration of the row's time; an hour covers a long call and clock skew. Past
#: it the candidate is dropped rather than merely scored at zero, so a row whose
#: whole field is out of range is `unattributed` — the honest answer, and the one
#: the dependency-graph contract's change-log rules provide for.
CHANGE_ATTRIBUTION_WINDOW_SECONDS = 3600

class CandidateIndex:
    """Attribution candidates ordered by call time, queried by a row's time.

    A candidate call at time ``t`` can attribute only rows whose ``created_at``
    lies within :data:`CHANGE_ATTRIBUTION_WINDOW_SECONDS` of ``t``, so scoring
    every row against every call is work the window has already excluded — and
    it is the product that made a two-week project's sync pass take minutes
    (``transcript-sync-rematches-the-whole-backlog-every-tick``).

    :meth:`in_window` returns the candidates a row could match, **in the order
    the full loop would have visited them**: the scorers sort by score and
    Python's sort is stable, so preserving collection order is what keeps
    scores, statuses and tie-breaks byte-identical to the brute-force pass.
    Candidates whose call carries no timestamp are always returned — the
    scorers handle them on their own terms — and a query with no row time
    returns everything, which is the case where no window exists at all.
    """

    __slots__ = ("_all", "_keys", "_timed", "_untimed")

    def __init__(
        self,
        candidates: Sequence[Any],
        *,
        timestamp: Callable[[Any], datetime | None],
    ) -> None:
        self._all: list[Any] = list(candidates)
        timed: list[tuple[datetime, int, Any]] = []
        untimed: list[tuple[int, Any]] = []
        for index, candidate in enumerate(self._all):
            moment = timestamp(candidate)
            if moment is None:
                untimed.append((index, candidate))
            else:
                timed.append((moment, index, candidate))
        try:
            timed.sort(key=lambda entry: (entry[0], entry[1]))
        except TypeError:
            # Timestamps that cannot be ordered against each other (a parser
            # mixing aware and naive datetimes) leave nothing to bisect. Every
            # query then returns the whole set and the scorer's own window
            # check does the narrowing, exactly as it did before this index.
            self._keys: list[datetime] = []
            self._timed: list[tuple[int, Any]] = []
            self._untimed = list(enumerate(self._all))
            return
        self._keys = [entry[0] for entry in timed]
        self._timed = [(entry[1], entry[2]) for entry in timed]
        self._untimed = untimed

    def in_window(
        self,
        change_time: datetime | None,
        *,
        window_seconds: float = CHANGE_ATTRIBUTION_WINDOW_SECONDS,
    ) -> list[Any]:
        if change_time is None:
            return list(self._all)
        try:
            span = timedelta(seconds=window_seconds)
            low = bisect_left(self._keys, change_time - span)
            high = bisect_right(self._keys, change_time + span)
        except TypeError:
            return list(self._all)
        selected = self._timed[low:high] + self._untimed
        selected.sort(key=lambda entry: entry[0])
        return [candidate for _index, candidate in selected]


_MCP_SERVER_NAME = "openphysics"

#: Characters OpenCode replaces in a surfaced MCP tool name.
_SANITIZE = re.compile(r"[^a-zA-Z0-9_-]")


def _wire_name(tool_id: str) -> str:
    """Render a canonical MCP tool id as the wire form Claude Code and Codex surface.

    ``comm.write_report`` → ``mcp__openphysics__comm_write_report``. Mirrors
    ``providers/claude_code/adapter.py:_claude_mcp_tool_name`` and the server-side
    flattening in ``mcp/server.py``; kept local so this leaf need not import the
    heavier adapter (the contract test pins equality against ``_claude_mcp_tool_name``).
    """
    return f"mcp__{_MCP_SERVER_NAME}__{tool_id.replace('.', '_')}"


def _opencode_wire_name(tool_id: str) -> str:
    """Render a canonical MCP tool id as the name OpenCode surfaces.

    OpenCode names an MCP tool ``sanitize(<server>) + "_" + sanitize(<tool>)``
    with ``sanitize`` replacing every character outside ``[a-zA-Z0-9_-]`` by
    ``_`` (``mcp/catalog.ts:117-119``), so ``comm.get_brief`` reaches the model —
    and the permission evaluator, and the plugin's ``tool.execute.before`` — as
    ``openphysics_comm_get_brief``. This is *not* the ``mcp__openphysics__<tool>``
    form :func:`_wire_name` produces for the other two harnesses; D13 puts both
    renderers here so the one canonical tool list has exactly one renderer per
    harness wire form.
    """
    return f"{_SANITIZE.sub('_', _MCP_SERVER_NAME)}_{_SANITIZE.sub('_', tool_id)}"


#: Public spelling of the OpenCode renderer. ``providers/opencode/render.py``
#: re-exports it under this name, so callers keep importing it from the adapter
#: package while there is one definition.
opencode_tool_name = _opencode_wire_name


_CC_WIRE_MENTION_RE = re.compile(rf"mcp__{re.escape(_MCP_SERVER_NAME)}__([A-Za-z0-9_]+)")


def rewrite_wire_names_for_opencode(text: str) -> str:
    """Rewrite the Claude Code/Codex wire spelling of any openphysics tool to
    OpenCode's, wherever it appears in composed text.

    Fragments teach the flattened name in the ``mcp__openphysics__<tool>``
    spelling; on OpenCode that tool is surfaced as ``openphysics_<tool>``
    instead, so text rendered for OpenCode takes the rewrite. Both spellings
    derive from the same flattened tool id, so the mapping is mechanical and
    total — correct for every tool that exists and for ones that do not yet —
    and idempotent (the output never matches the pattern).
    """
    prefix = _SANITIZE.sub("_", _MCP_SERVER_NAME)
    return _CC_WIRE_MENTION_RE.sub(lambda m: f"{prefix}_{m.group(1)}", text)


def attribution_matcher_body() -> str:
    """The ``a|b|c|d`` alternation of wire names for the Layer-1 PreToolUse matcher.

    Covers both injection families — the attribution tools
    (``subagent_session_id``) and the session-identity tools (``session_id``);
    the hook body picks the parameter per tool. Callers wrap it per harness:
    Codex anchors it (``^(<body>)$``) so the ``Write`` PostToolUse matcher
    cannot substring-collide on the trailing ``write`` of
    ``comm_write_report``; Claude Code uses the bare body (matched via
    ``re.match``).
    """
    return "|".join(
        _wire_name(tool_id)
        for tool_id in (*ATTRIBUTION_TOOL_IDS, *SESSION_IDENTITY_TOOL_IDS)
    )
