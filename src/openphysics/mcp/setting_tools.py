"""``setting.*`` MCP tools — the agent's read/write surface for project config.

``get_config`` is the only agent-facing config read: the ``project_description``
state subscription carries just ``research_question`` and ``conventions``, and the
Settings HTTP reads are extension-only, so without this an agent cannot see a
capability toggle or a workflow knob at all.

``set_config`` writes. A mapping for a group of settings is taken apart, and each
setting is gated on its own (still-at-default applies; user-set stages for the user
to accept, as do the settings that always stage and the capability knobs an agent
may not apply), so the response reports per-setting outcomes rather than a single
verdict.
"""

from __future__ import annotations

from typing import Any

from ._error_envelope import envelope_domain_errors
from ._signatures import optional_param, required_param, tool_signature
from .registry import mcp_tool


@mcp_tool(
    tool_id="setting.get_config",
    namespace="setting",
    classification="wizard",
    signature=tool_signature(
        optional_param("paths", list[str] | None),
    ),
    description=(
        "Read project settings. Pass a list of dotted paths (e.g. "
        "['workflow.max_rounds', 'capabilities.literature.enabled']), or omit "
        "paths / pass ['all'] for every knob. Capability knobs live under "
        "capabilities.<id>.<knob>. "
        "Returns effective "
        "values (the resolved cascade), so you cannot tell a value the user set "
        "from an inherited default."
    ),
)
def setting_get_config(backend: Any, *, paths: list[str] | None = None) -> str:
    return backend.formatting.format_setting_get_config(
        backend.get_config(paths=paths)
    )


@mcp_tool(
    tool_id="setting.set_config",
    namespace="setting",
    classification="wizard",
    signature=tool_signature(
        required_param("values", dict[str, Any]),
    ),
    description=(
        "Write project settings: a {dotted_path: value} mapping, one outcome per "
        "path — a rejected path never blocks the rest. A path still at its default "
        "applies at once; one already set in this project stages for the user's "
        "approval, and a later batch merges into that pending edit. "
        "The autonomy settings (workflow.auto_target, auto_guidance, "
        "auto_node_edits, auto_flag_clearing, full_auto), "
        # The description's list of what always stages
        "workflow.flag_repair_mode, workflow.max_rounds, workflow.verdict_threshold "
        "and every integration.* setting always stage. "
        "A mapping for a group of settings (workflow, capabilities.<id>) is taken "
        "apart, and each setting has its own outcome; the `staff` path "
        "takes a member patch and always stages. Shapes, keys, and values: the "
        "`openphysics-config` skill."
    ),
)
@envelope_domain_errors
def setting_set_config(backend: Any, *, values: dict[str, Any]) -> str:
    return backend.formatting.format_setting_set_config(
        backend.set_config(values=values, actor="agent")
    )


@mcp_tool(
    tool_id="setting.get_wizard_state",
    namespace="setting",
    classification="wizard",
    signature=tool_signature(),
    description=(
        "Read the bootstrap wizard state in one call: wizard_active, the live "
        "research_question and conventions, each capability's enabled/available "
        "record, the onboarded files with their per-item build-upon stances, "
        "the imported transcripts, and any targets or guidance already present."
    ),
)
def setting_get_wizard_state(backend: Any) -> str:
    return backend.formatting.format_setting_get_wizard_state(
        backend.get_wizard_state()
    )
