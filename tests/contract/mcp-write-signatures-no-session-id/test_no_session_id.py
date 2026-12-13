"""MCP write-tool signatures must not take session/turn/role ids.

Per ``principles.md`` / ``daemon-api-contract.md:354-356`` the MCP
boundary never requires the agent to supply provider-side attribution
identifiers; attribution is reconstructed after the fact via transcript
parsing. This contract test introspects every registered write-tool's
signature and asserts the forbidden parameter set is absent.

Write classifications under the gate: ``writeable_artifact``, ``target``,
``communication``, ``guidance``, ``prenode_specific``.
"""

from __future__ import annotations

import pytest

from openphysics.mcp.server import build_registry


WRITE_CLASSIFICATIONS = frozenset(
    {
        "writeable_artifact",
        "target",
        "communication",
        "guidance",
        "prenode_specific",
    }
)

FORBIDDEN_PARAMS = frozenset({"session_id", "turn_id", "role_id"})


def _write_tools():
    registry = build_registry()
    return [
        (tool_id, metadata)
        for tool_id, (metadata, _) in sorted(registry.items())
        if metadata.classification in WRITE_CLASSIFICATIONS
    ]


@pytest.mark.parametrize("case", _write_tools(), ids=lambda case: case[0])
def test_write_tool_signature_has_no_attribution_params(case) -> None:
    tool_id, metadata = case
    parameter_names = set(metadata.signature.parameters)
    leaked = parameter_names & FORBIDDEN_PARAMS
    assert not leaked, (
        f"write tool {tool_id!r} ({metadata.handler_module}) declares "
        f"forbidden attribution params: {sorted(leaked)}"
    )


def test_at_least_one_write_tool_is_under_gate() -> None:
    """Sanity check: the gate covers at least the core write surface."""

    cases = _write_tools()
    tool_ids = {tool_id for tool_id, _ in cases}
    must_be_covered = {
        "graph.store_node",
        "graph.store_prenode",
        "graph.delete_node",
        "target.propose",
        "target.update_target",
        "comm.write_brief",
        "comm.write_report",
        "comm.judge_prenode",
        "guidance.propose",
    }
    missing = must_be_covered - tool_ids
    assert not missing, (
        f"expected the no-session-id gate to cover {sorted(must_be_covered)} "
        f"but {sorted(missing)} did not appear under any write classification"
    )


def test_get_status_signature_is_the_serve_cursor_surface() -> None:
    """get-status-overhaul-v2 §2: the serve identity rides a harness-filled
    ``session_id`` and the agent-managed protocol params must not re-grow —
    ``scope`` and ``baseline_token`` live on the HTTP dashboard surface only."""
    registry = build_registry()
    metadata, _ = registry["workflow.get_status"]
    assert set(metadata.signature.parameters) == {"role_set", "full", "session_id"}
