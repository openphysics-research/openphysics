"""Composer ↔ MCP-registry bridge.

The MCP registry is the source of truth for tool ids and their
prenode/graph-walking classification. The composer consumes that registry
to (a) validate ``tool_group`` fragments and ``role.primary_tools`` lists,
and (b) classify the composed tool-list per role for the prenode-access
contract test.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class ToolClassification:
    """Per-tool classification surface for composer consumers."""

    tool_id: str
    namespace: str
    classification: str
    capability_owner: str | None
    prenode_specific: bool


def load_mcp_tool_classifications() -> tuple[ToolClassification, ...]:
    """Return classification entries from the live MCP registry."""
    from openphysics.mcp.server import build_registry

    registry = build_registry()
    rows: list[ToolClassification] = []
    for tool_id, (metadata, _handler) in registry.items():
        rows.append(
            ToolClassification(
                tool_id=tool_id,
                namespace=metadata.namespace,
                classification=metadata.classification,
                capability_owner=metadata.capability_owner,
                prenode_specific=metadata.classification == "prenode_specific",
            )
        )
    rows.sort(key=lambda row: row.tool_id)
    return tuple(rows)


def known_tool_ids() -> set[str]:
    """All tool ids registered by the per-domain MCP modules."""
    return {row.tool_id for row in load_mcp_tool_classifications()}


def prenode_specific_tool_ids() -> set[str]:
    """Tool ids classified as prenode-specific — the composition gate."""
    return {row.tool_id for row in load_mcp_tool_classifications() if row.prenode_specific}
