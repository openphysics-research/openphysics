"""Registry-metadata contract: locks the composer's input shape.

The composer reads :func:`openphysics.mcp.server.build_registry` to
decide which tools to include in each role's tool list. These assertions
fix the contract the composer relies on.
"""

from __future__ import annotations

import inspect


from openphysics.mcp.registry import ToolMetadata
from openphysics.mcp.server import build_registry


_VALID_CAPABILITY_OWNERS = frozenset(
    {None, "mathematica", "maple", "latex", "literature", "cartography"}
)

_VALID_CLASSIFICATIONS = frozenset(
    {
        "graph_walking",
        "prenode_specific",
        "writeable_artifact",
        "communication",
        "target",
        "guidance",
        "cluster",
        "capability",
        "workflow_read",
        "wizard",
        "sharing",
    }
)


# The tools the composer places by role contract rather than universally
# (`principles.md` §3.5). Which roles hold which is the prenode-access gating
# contract's business; this set is the composer's input.
PRENODE_SPECIFIC_TOOLS = frozenset(
    {
        "graph.store_prenode",
        "graph.store_prenodes_batch",
        "graph.delete_prenode",
        "graph.get_my_prenodes",
        "graph.get_prenode",
        "graph.get_prenode_queue",
        "graph.mark_draft_resolved",
        "comm.judge_prenode",
    }
)


def test_every_tool_has_required_metadata_fields() -> None:
    registry = build_registry()
    assert registry, "expected at least one tool in the registry"
    for tool_id, (metadata, handler) in registry.items():
        assert isinstance(metadata, ToolMetadata)
        assert metadata.tool_id == tool_id
        assert metadata.namespace, f"{tool_id} missing namespace"
        assert metadata.classification, f"{tool_id} missing classification"
        assert isinstance(metadata.signature, inspect.Signature), (
            f"{tool_id} missing inspect.Signature"
        )
        assert metadata.handler_module, f"{tool_id} missing handler_module"


def test_every_classification_is_in_the_locked_set() -> None:
    registry = build_registry()
    for tool_id, (metadata, _) in registry.items():
        assert metadata.classification in _VALID_CLASSIFICATIONS, (
            f"{tool_id} has unknown classification {metadata.classification!r}"
        )


def test_capability_owners_match_the_v01_allowlist() -> None:
    registry = build_registry()
    for tool_id, (metadata, _) in registry.items():
        assert metadata.capability_owner in _VALID_CAPABILITY_OWNERS, (
            f"{tool_id} has unknown capability_owner {metadata.capability_owner!r}"
        )


def test_prenode_specific_set_matches_composer_contract() -> None:
    """The composer must see exactly this prenode-specific set."""

    registry = build_registry()
    actual = {
        tool_id
        for tool_id, (metadata, _) in registry.items()
        if metadata.classification == "prenode_specific"
    }
    assert actual == PRENODE_SPECIFIC_TOOLS, (
        f"prenode-specific set drift: actual={sorted(actual)} "
        f"expected={sorted(PRENODE_SPECIFIC_TOOLS)}"
    )


def test_capability_namespace_tools_declare_capability_owner() -> None:
    registry = build_registry()
    for tool_id, (metadata, _) in registry.items():
        if metadata.classification == "capability":
            assert metadata.capability_owner is not None, (
                f"capability tool {tool_id} missing capability_owner"
            )


def test_workflow_read_tools_have_no_capability_owner() -> None:
    registry = build_registry()
    for tool_id, (metadata, _) in registry.items():
        if metadata.classification == "workflow_read":
            assert metadata.capability_owner is None, (
                f"workflow read tool {tool_id} unexpectedly tied to capability {metadata.capability_owner!r}"
            )


def test_cluster_tools_are_owned_by_cartography_capability() -> None:
    """Architecture contract: ``cartography.enabled=false`` must drop the
    ``cluster.*`` MCP tools from the live tool list. The gate works by
    matching ``capability_owner`` on each tool against the enabled
    capability set in ``mcp/server.py:_enabled_tools``."""
    registry = build_registry()
    cluster_tools = [
        (tool_id, metadata)
        for tool_id, (metadata, _) in registry.items()
        if metadata.namespace == "cluster"
    ]
    assert cluster_tools, "expected at least one cluster.* tool"
    for tool_id, metadata in cluster_tools:
        assert metadata.capability_owner == "cartography", (
            f"{tool_id} must be owned by the cartography capability so the "
            f"cartography.enabled gate disables it; got {metadata.capability_owner!r}"
        )
        assert metadata.capability_tool_name is not None, (
            f"{tool_id} needs capability_tool_name so the dispatcher can "
            "match it against CartographyCapability.mcp_tools()."
        )
