"""``workflow.*`` MCP tools — observational workflow / state-update reads,
plus the papercut record.

The ``get_*`` tools are advisory and observational; they never mutate graph,
target, communication, or settings state. ``workflow.get_turn_status`` and
``workflow.get_turn_log`` consume the transcript watcher's
observed-session cache. ``workflow.record_papercut`` is the namespace's one
write: it appends to the papercut log and touches no other state.
"""

from __future__ import annotations

from typing import Any, Literal

from ._error_envelope import envelope_domain_errors
from ._node_notes import without_node_note_values
from ._signatures import optional_param, required_param, tool_signature
from .registry import mcp_tool


@mcp_tool(
    tool_id="workflow.get_status",
    namespace="workflow",
    classification="workflow_read",
    signature=tool_signature(
        required_param("role_set", str),
        optional_param("full", bool),
        optional_param("session_id", str | None),
    ),
    description=(
        "Retrieve your workflow dashboard: your role's operational-state "
        "blocks plus any instructions the current project state triggers. "
        "role_set is your staff-member key, printed verbatim at the top of "
        "your bundle (i.e. 'orchestrator', or 'assistant', or "
        "'orchestrator--assistant' for a merged thread). Sections unchanged "
        "since your last workflow.get_status arrive collapsed; pass full=true to expand "
        "everything (after a context reset, or when a collapsed line "
        "contradicts your memory). session_id is harness-filled; leave it "
        "unset."
    ),
)
def workflow_get_status(
    backend: Any,
    *,
    role_set: str,
    full: bool = False,
    session_id: str | None = None,
) -> str:
    result = backend.get_workflow_status(
        role_set=role_set,
        session_id=session_id,
        full=full,
    )
    return backend.formatting.format_workflow_get_status(result)


@mcp_tool(
    tool_id="workflow.get_readiness",
    namespace="workflow",
    classification="workflow_read",
    signature=tool_signature(),
    description=(
        "Retrieve the full provider/capability readiness envelope — the "
        "drill-down for the readiness summary your startup bundle delivers. "
        "Returns every check (id, status, severity, message) plus overall "
        "status and setup actions."
    ),
)
def workflow_get_readiness(backend: Any) -> str:
    return backend.formatting.format_workflow_get_readiness(
        backend.readiness_for_agent()
    )


@mcp_tool(
    tool_id="workflow.get_staff_roster",
    namespace="workflow",
    classification="workflow_read",
    signature=tool_signature(),
    description=(
        "List the dispatchable composed staff members — role-set keys, "
        "author/critic kind, model/effort, and per-role delegation summaries. "
        "These are the keys you brief against; main-thread bundles are "
        "excluded."
    ),
)
def workflow_get_staff_roster(backend: Any) -> str:
    return backend.formatting.format_workflow_get_staff_roster(backend.get_staff_roster())


@mcp_tool(
    tool_id="workflow.get_changes",
    namespace="workflow",
    classification="workflow_read",
    signature=tool_signature(
        optional_param("limit", int | None, 100),
        optional_param("operations", list[str] | None),
        optional_param("target_kinds", list[str] | None),
        optional_param("actors", list[str] | None),
        optional_param("since", str | None),
        optional_param("until", str | None),
        optional_param("group_by", Literal["target", "session", "time"] | None),
    ),
    description=(
        "The recent change-log rows — the on-demand drill-down for the "
        "recent_changes_summary your startup bundle delivers in counts. Each row "
        "is one mutation (time, actor, operation, target, field delta). Filter by "
        "`operations` (event type — e.g. create, update, flag, verify, "
        "judge_prenode), `target_kinds` (node / target / paper), "
        "`actors` (human / agent / system), and a `since`/`until` ISO-8601 window; "
        "filters apply before `limit` so a rare event survives the recent window. "
        "limit defaults to 100; pass null to omit the cap and read the full "
        "filtered window. Optional `group_by` (target / session / time) buckets "
        "the rows."
    ),
)
def workflow_get_changes(
    backend: Any,
    *,
    limit: int | None = 100,
    operations: list[str] | None = None,
    target_kinds: list[str] | None = None,
    actors: list[str] | None = None,
    since: str | None = None,
    until: str | None = None,
    group_by: Literal["target", "session", "time"] | None = None,
) -> str:
    result = backend.get_changes(
        limit=limit,
        operations=operations,
        target_kinds=target_kinds,
        actors=actors,
        since=since,
        until=until,
        group_by=group_by,
    )
    return backend.formatting.format_workflow_get_changes({
        **result,
        "changes": [without_node_note_values(change) for change in result["changes"]],
    })


@mcp_tool(
    tool_id="workflow.get_turn_diff",
    namespace="workflow",
    classification="workflow_read",
    signature=tool_signature(required_param("turn_id", str)),
    description="Compose a transcript-derived diff for one turn.",
)
def workflow_get_turn_diff(backend: Any, *, turn_id: str) -> str:
    result = backend.get_turn_diff(turn_id)
    return backend.formatting.format_workflow_get_turn_diff(result)


@mcp_tool(
    tool_id="workflow.get_turn_status",
    namespace="workflow",
    classification="workflow_read",
    signature=tool_signature(optional_param("session_id", str | None)),
    description=(
        "Compact current-turn state for one session derived from the "
        "transcript watcher's observed-session cache. Returns "
        "session_id, session_kind, role_attribution, model, "
        "current_turn (turn_id/status/tool_call_count/started_at/"
        "completed_at), and total_turns. Omits session_id to target "
        "the most recently updated session."
    ),
)
def workflow_get_turn_status(backend: Any, *, session_id: str | None = None) -> str:
    return backend.formatting.format_workflow_get_turn_status(
        backend.get_turn_status(session_id=session_id)
    )


@mcp_tool(
    tool_id="workflow.get_turn_log",
    namespace="workflow",
    classification="workflow_read",
    signature=tool_signature(
        optional_param("session_id", str | None),
        optional_param("turn_id", str | None),
    ),
    description=(
        "Transcript-derived turn log. With turn_id, returns the one "
        "turn's tool-call list across all sessions. With session_id "
        "only, returns every turn in that session. With neither, "
        "returns the most recently updated session's turns. Each tool "
        "call carries call_id, name, tool_id, and parsed arguments."
    ),
)
def workflow_get_turn_log(
    backend: Any,
    *,
    session_id: str | None = None,
    turn_id: str | None = None,
) -> str:
    return backend.formatting.format_workflow_get_turn_log(
        backend.get_turn_log(session_id=session_id, turn_id=turn_id)
    )


@mcp_tool(
    tool_id="workflow.record_papercut",
    namespace="workflow",
    classification="writeable_artifact",
    signature=tool_signature(
        required_param("note", str),
        optional_param("surface", str | None),
        optional_param("subagent_session_id", str | None),
    ),
    description=(
        "Record a moment of friction: a tool or instruction that did not work "
        "as described, a situation you were not told how to handle, something "
        "that cost you a detour. note is what happened, in one to three "
        "sentences; surface names the tool id, skill, or setting involved. "
        "subagent_session_id is harness-filled; leave it unset."
    ),
)
@envelope_domain_errors(formatter="format_workflow_record_papercut")
def workflow_record_papercut(
    backend: Any,
    *,
    note: str,
    surface: str | None = None,
    subagent_session_id: str | None = None,
) -> str:
    return backend.formatting.format_workflow_record_papercut(
        backend.record_papercut(
            note=note,
            surface=surface,
            subagent_session_id=subagent_session_id,
        )
    )
