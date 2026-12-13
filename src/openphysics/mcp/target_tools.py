"""``target.*`` MCP tools — workflow-document propose / update / get / transition.

`target.propose` is the Assistant-driven path (writes
``state=draft, active=False``); `target.update_target` patches non-locked fields
and rejects ``active`` to enforce dashboard-only ownership of that flag.
`target.get_target` returns the canonical row; `target.list_targets` lists every
target, active or not, one line each and a page at a time.
The user-vetted creation path is the daemon ``POST /target/create``
HTTP endpoint (dashboard), backed by the store's `target_create`.

`make_plan_if_none_present` is unset by default on `target.propose`: the store
resolves an unnamed value from the project's `workflow.make_plan_if_none_present`.

`target.transition` (its `draft → ready` edge), `target.resume`,
`target.accept_blocked`, `target.accept_incomplete` and `target.complete` commit
a target's lifecycle decisions, which are the user's; each refuses an agent
actor unless the effective ``workflow.auto_target`` setting delegates them, so
the dashboard routes stay the default path. Under that setting
`target.complete` completes any target that is not completed; the user's
confirm-done item stays theirs.

Validation failures and guard refusals on the write surface (`target.propose` /
`target.update_target` / `target.transition` / `target.accept_incomplete` /
`target.resume` / `target.accept_blocked` / `target.complete`) return the
documented error envelope ``{ok:false, errors:[{message}]}`` and do not write.
"""

from __future__ import annotations

from typing import Any, Callable

from .._vocab_literals import TargetType

from ..errors import ValidationError
from ..workflow.transitions import AGENT_TRANSITION_EDGES
from ._error_envelope import envelope_domain_errors
from ._page_size import list_page_size
from ._signatures import optional_param, required_param, tool_signature
from .registry import mcp_tool

# Derived from the validated edge graph (minus the daemon-owned edges), so the
# tool's advertised edges cannot drift from what the dispatcher accepts.
_AGENT_TRANSITION_DESC = ", ".join(
    f"{frm}→{to}" for frm, to in sorted(AGENT_TRANSITION_EDGES)
)


def _written(
    call: Callable[[], dict[str, Any]],
    formatter: Callable[[dict[str, Any]], str],
) -> str:
    """Render the success envelope ``{ok:true, target:{...}}``.

    Each tool passes its own formatter so the rendering lives in
    :mod:`openphysics.formatting`. A guard refusal never reaches here: it
    raises past this helper into the tool's error envelope, which routes
    through the same formatter."""

    return formatter({"ok": True, "target": call()})


@mcp_tool(
    tool_id="target.propose",
    namespace="target",
    classification="target",
    signature=tool_signature(
        required_param("label", str),
        optional_param("type", TargetType, "essential"),
        optional_param("deliverables", list[str] | None),
        optional_param("suggested_stages", list[str] | None),
        optional_param("suggested_nodes", list[str] | None),
        optional_param("suggested_artifacts", list[str] | None),
        optional_param("one_off_instructions", list[str] | None),
        optional_param("make_plan_if_none_present", bool | None),
        optional_param("dependencies", list[str] | None),
    ),
    description=(
        "Propose a target for user review. "
        "label is a short plain-language name for the commitment, like a paper "
        "section title — e.g. 'Graviton factor cancellation: wall vs. mixed'. "
        "Node labels are SNAKE_CASE; target labels are prose. "
        "deliverables define the objective of the target. "
        "suggested_stages offer a nonbinding decomposition and/or strategy. "
        "suggested_nodes are graph nodes which may be relevant to the target. "
        "suggested_artifacts records source references: "
        "workspace-relative file paths, DOIs, or arXiv ids. "
        "one_off_instructions are rules or constraints agents should adhere to "
        "for this target only. dependencies are other targets whose completion "
        "should gate starting this target."
    ),
)
@envelope_domain_errors
def target_propose(
    backend: Any,
    *,
    label: str,
    type: TargetType = "essential",
    deliverables: list[str] | None = None,
    suggested_stages: list[str] | None = None,
    suggested_nodes: list[str] | None = None,
    suggested_artifacts: list[str] | None = None,
    one_off_instructions: list[str] | None = None,
    make_plan_if_none_present: bool | None = None,
    dependencies: list[str] | None = None,
) -> str:
    return _written(
        lambda: backend.store.target_propose(
            label=label,
            type=type,
            deliverables=deliverables,
            suggested_stages=suggested_stages,
            suggested_nodes=suggested_nodes,
            suggested_artifacts=suggested_artifacts,
            one_off_instructions=one_off_instructions,
            make_plan_if_none_present=make_plan_if_none_present,
            dependencies=dependencies,
            actor="agent",
        ),
        backend.formatting.format_target_propose,
    )


@mcp_tool(
    tool_id="target.update_target",
    namespace="target",
    classification="target",
    signature=tool_signature(
        required_param("label", str),
        optional_param("type", TargetType | None),
        optional_param("deliverables", list[str] | None),
        optional_param("suggested_stages", list[str] | None),
        optional_param("suggested_nodes", list[str] | None),
        optional_param("suggested_artifacts", list[str] | None),
        optional_param("one_off_instructions", list[str] | None),
        optional_param("make_plan_if_none_present", bool | None),
        optional_param("dependencies", list[str] | None),
    ),
    description=(
        "Patch the content of the target with specified ``label``. "
        "Omitted parameters are unchanged by the update. "
    ),
)
@envelope_domain_errors
def target_update_target(
    backend: Any,
    *,
    label: str,
    type: TargetType | None = None,
    deliverables: list[str] | None = None,
    suggested_stages: list[str] | None = None,
    suggested_nodes: list[str] | None = None,
    suggested_artifacts: list[str] | None = None,
    one_off_instructions: list[str] | None = None,
    make_plan_if_none_present: bool | None = None,
    dependencies: list[str] | None = None,
) -> str:
    target_id = backend.resolve_target(label)
    changes: dict[str, Any] = {}
    if type is not None:
        changes["type"] = type
    if deliverables is not None:
        changes["deliverables"] = deliverables
    if suggested_stages is not None:
        changes["suggested_stages"] = suggested_stages
    if suggested_nodes is not None:
        changes["suggested_nodes"] = suggested_nodes
    if suggested_artifacts is not None:
        changes["suggested_artifacts"] = suggested_artifacts
    if one_off_instructions is not None:
        changes["one_off_instructions"] = one_off_instructions
    if make_plan_if_none_present is not None:
        changes["make_plan_if_none_present"] = make_plan_if_none_present
    if dependencies is not None:
        changes["dependencies"] = dependencies
    return _written(
        lambda: backend.target_update(target_id, actor="agent", **changes),
        backend.formatting.format_target_update_target,
    )


@mcp_tool(
    tool_id="target.get_target",
    namespace="target",
    classification="target",
    signature=tool_signature(required_param("label", str)),
    description="Retrieve a target by its label.",
)
def target_get_target(backend: Any, *, label: str) -> str:
    result = backend.target_get(backend.resolve_target(label))
    return backend.formatting.format_target_get_target(result)


@mcp_tool(
    tool_id="target.list_targets",
    namespace="target",
    classification="target",
    signature=tool_signature(
        optional_param("state", str | None),
        optional_param("active", bool | None),
        optional_param("query", str | None),
        optional_param("offset", int, 0),
    ),
    description=(
        "List the project's targets, active or not, in label order: one line "
        "each with its label, state, whether it is active, and its first "
        "deliverable. Arguments, all optional: `state` (`draft`, `ready`, "
        "`queued`, `inflight`, `blocked` or `completed`) keeps the targets in "
        "that state; `active` (`true` or `false`) keeps the active or the "
        "inactive ones; `query` keeps the targets whose label or a deliverable "
        "contains the text, in any letter case; `offset` (default 0) starts the "
        "page at that row. The render names the call for the next page. "
        "`target.get_target` reads one target whole."
    ),
)
def target_list_targets(
    backend: Any,
    *,
    state: str | None = None,
    active: bool | None = None,
    query: str | None = None,
    offset: int = 0,
) -> str:
    if not isinstance(offset, int) or isinstance(offset, bool) or offset < 0:
        raise ValidationError("offset must be a non-negative integer.")
    query = query.strip() if isinstance(query, str) and query.strip() else None
    rows = backend.agent_list_targets(state=state, active=active, query=query)
    page_size = list_page_size(backend)
    return backend.formatting.format_target_list_targets(
        rows[offset : offset + page_size],
        state=state,
        active=active,
        query=query,
        total=len(rows),
        offset=offset,
    )


@mcp_tool(
    tool_id="target.transition",
    namespace="target",
    classification="target",
    signature=tool_signature(
        required_param("label", str),
        required_param("to_state", str),
        optional_param("reason", str | None),
    ),
    description=(
        "Advance a target across the validated lifecycle graph. The edge "
        f"(current_state → to_state) must be one of: {_AGENT_TRANSITION_DESC}. "
        "The dispatch-flow edges (queued / inflight) and the terminal verdicts "
        "(inflight → completed | blocked) are daemon-owned — decided from "
        "get_status, brief creation, and the closing report — and not accepted "
        "here. ``draft → ready`` is the user's sign-off and is refused for "
        "agents unless the ``workflow.auto_target`` setting is on. "
        "``inflight → ready`` is the failed-dispatch declaration — commit it "
        "only when the user or orchestrator concludes the dispatch is dead "
        "(session lost, nothing produced). It abandons the revision's open "
        "brief when no work was produced, so a corrected brief can be written. "
        "Invalid edges return ``{ok:false, errors:[...]}`` and do not write."
    ),
)
@envelope_domain_errors
def target_transition(
    backend: Any, *, label: str, to_state: str, reason: str | None = None
) -> str:
    target_id = backend.resolve_target(label)
    return _written(
        lambda: backend.target_transition(
            target_id, to_state=to_state, reason=reason, actor="agent"
        ),
        backend.formatting.format_target_transition,
    )


@mcp_tool(
    tool_id="target.accept_incomplete",
    namespace="target",
    classification="target",
    signature=tool_signature(
        required_param("label", str),
        required_param("reason", str),
    ),
    description=(
        # Target.accept_incomplete's description, its sentence on the setting.
        "Accept the remainder of an incomplete closing report: the target "
        "completes (``<state> → completed``) with the given reason recorded. It "
        "overrides the report's unchecked items and nothing else: no other brief "
        "of the target may be open, the report must not be blocked or answered by "
        "a resume, and, where the loop has a Critic, the Critic's closing report "
        "must approve every product; otherwise it refuses, naming what is unmet. "
        "An incomplete report in the middle of a loop needs no acceptance: the "
        "next round is briefed. "
        "Available only while the effective ``workflow.auto_target`` setting is "
        "on; otherwise the dashboard's Mark completed is the route — put the "
        "remainder to the user. "
        "Returns ``{ok:false, errors:[...]}`` and does not write on refusal."
    ),
)
@envelope_domain_errors
def target_accept_incomplete(backend: Any, *, label: str, reason: str) -> str:
    target_id = backend.resolve_target(label)
    return _written(
        lambda: backend.accept_incomplete_report(
            target_id, reason=reason, actor="agent"
        ),
        backend.formatting.format_target_accept_incomplete,
    )


@mcp_tool(
    tool_id="target.complete",
    namespace="target",
    classification="target",
    signature=tool_signature(
        required_param("label", str),
        required_param("reason", str),
    ),
    description=(
        # Target.complete's description.
        "Complete a target that is not completed (``<state> → completed``, no "
        "revision bump) with the given reason recorded, as the dashboard's Mark "
        "completed does. Available only while the effective "
        "``workflow.auto_target`` setting is on; otherwise Mark completed is the "
        "route — put the completion to the user. The user's \"Completed — "
        "confirm done\" item stays theirs. The tool checks no condition of "
        "completion: where the closing report is incomplete or blocked, "
        "`target.accept_incomplete` and `target.accept_blocked` are the tools "
        "that do. Returns ``{ok:false, errors:[...]}`` and does not write on "
        "refusal."
    ),
)
@envelope_domain_errors
def target_complete(backend: Any, *, label: str, reason: str) -> str:
    target_id = backend.resolve_target(label)
    return _written(
        lambda: backend.agent_complete_target(target_id, reason=reason, actor="agent"),
        backend.formatting.format_target_complete,
    )


@mcp_tool(
    tool_id="target.resume",
    namespace="target",
    classification="target",
    signature=tool_signature(
        required_param("label", str),
        required_param("reason", str),
    ),
    description=(
        # Target.resume's description.
        "Continue a blocked or completed target on its current revision "
        "(``blocked/completed → ready``, no revision bump): briefs, reports, "
        "judgments, and approvals stay linked. Available only while the "
        "effective ``workflow.auto_target`` setting is on; otherwise the "
        "dashboard's Resume is the route — surface the option, the human "
        "commits. Returns ``{ok:false, errors:[...]}`` and does not write on "
        "refusal."
    ),
)
@envelope_domain_errors
def target_resume(backend: Any, *, label: str, reason: str) -> str:
    target_id = backend.resolve_target(label)
    return _written(
        lambda: backend.resume_target(target_id, reason=reason, actor="agent"),
        backend.formatting.format_target_resume,
    )


@mcp_tool(
    tool_id="target.accept_blocked",
    namespace="target",
    classification="target",
    signature=tool_signature(
        required_param("label", str),
        required_param("reason", str),
    ),
    description=(
        # Target.accept_blocked's description.
        "Accept a blocked target as it stands (``blocked → completed``, no "
        "revision bump): the blocker is judged non-essential and the target "
        "completes at its current revision. Available only while the effective "
        "``workflow.auto_target`` setting is on; otherwise the dashboard's "
        "Accept blocked is the route — surface the option, the human commits. "
        "Returns ``{ok:false, errors:[...]}`` and does not write on refusal."
    ),
)
@envelope_domain_errors
def target_accept_blocked(backend: Any, *, label: str, reason: str) -> str:
    target_id = backend.resolve_target(label)
    return _written(
        lambda: backend.accept_blocked(target_id, reason=reason, actor="agent"),
        backend.formatting.format_target_accept_blocked,
    )
