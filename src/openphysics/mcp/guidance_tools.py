"""``guidance.*`` MCP tools — project-guidance entry proposals.

``guidance.propose`` is the agent's content-only write surface, merging by id via
the ``propose_guidance_entries`` store helper: each submitted entry is added or
refined; rows the agent does not submit are left untouched (the agent is not the
list owner — the dashboard is, through ``update_project_guidance``). The agent
controls only lesson content (``content`` / ``title`` / ``tags`` /
``author_role``); the authority fields (``enabled`` / ``author_kind`` /
``ordering``) are rejected by the payload contract, never honored. A new lesson
lands ``enabled=0`` (pending) with ``author_kind='agent'`` so the dashboard's
"Lessons" view surfaces it for user approval before it composes into bundles —
unless the effective ``workflow.auto_guidance`` is on, which is the user
delegating that approval. ``author_kind`` is write-once, so a later refine never
re-attributes a lesson.
"""

from __future__ import annotations

from typing import Any, Mapping

from ._payload_contract import enforce, render_rules, required_guidance_entries
from ._error_envelope import envelope_domain_errors
from ._signatures import required_param, tool_signature
from .registry import mcp_tool


GUIDANCE_PROPOSE_CONTRACT = (required_guidance_entries("entries"),)


@mcp_tool(
    tool_id="guidance.propose",
    namespace="guidance",
    classification="guidance",
    signature=tool_signature(required_param("entries", list[dict[str, Any]])),
    description=(
        "Add or refine project-guidance lessons and re-render the markdown "
        "mirror. Each entry is upserted by id; entries you do not submit are left "
        "untouched. A new lesson lands pending the user's approval before it "
        "takes effect, unless the project's auto_guidance setting (or "
        "workflow.full_auto) is on. A lesson reaches every agent unless a tag "
        "names its audience: `only-main` for the main agents, `only-<role_id>` "
        "(e.g. `only-calculator`) for the agents holding that role; several such "
        "tags add up. Read "
        "the current list first with guidance.get_guidance to "
        "reuse an existing id when refining one. Payload contract:\n"
        + render_rules(GUIDANCE_PROPOSE_CONTRACT)
    ),
)
@envelope_domain_errors
def guidance_propose(backend: Any, *, entries: list[Mapping[str, Any]]) -> str:
    enforce(GUIDANCE_PROPOSE_CONTRACT, {"entries": entries})
    result = backend.store.propose_guidance_entries(entries, actor="agent")
    return backend.formatting.format_guidance_propose(result)


@mcp_tool(
    tool_id="guidance.get_guidance",
    namespace="guidance",
    classification="guidance",
    signature=tool_signature(),
    description=(
        "Read the project-guidance entries (the list guidance.propose adds to or "
        "updates): each entry in effect with its id, tags and content, whoever "
        "it is addressed to."
    ),
)
def guidance_get_guidance(backend: Any) -> str:
    return backend.formatting.format_guidance_get_guidance(
        backend.store.get_project_guidance()
    )
