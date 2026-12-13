"""DF4-2 contract: an agent-writable resource is agent-readable.

If an actor can WRITE a resource through its transport, it must be able to
READ it back through that same transport. The defect this locks: a write tool
(``setting.set_config``, ``guidance.propose``) existing on the MCP surface
with its only read on a different transport (HTTP), so the producing agent
cannot confirm or build on what it just wrote.

The pairs are enumerated here because ``ToolMetadata`` carries no read/write
direction signal to derive them from. Adding a new agent-writable resource
means adding its (write, read) row below.

Intentional asymmetry — NOT a violation: ``get_blame`` (``GET /blame/{label}``)
is a backend/dashboard read for the human, not an agent surface. Nothing the
agent writes is "blame", so it has no MCP read by design. Do not add one to
satisfy this test.
"""

from __future__ import annotations

import pytest

from openphysics.mcp.server import build_registry


# resource label -> (MCP write tool id, MCP read tool id)
_AGENT_READ_WRITE_PAIRS: dict[str, tuple[str, str]] = {
    "project config": ("setting.set_config", "setting.get_config"),
    "project guidance": ("guidance.propose", "guidance.get_guidance"),
    "brief": ("comm.write_brief", "comm.get_brief"),
    "report": ("comm.write_report", "comm.get_report"),
    "relay": ("comm.write_relay", "comm.get_latest_relay"),
}


@pytest.mark.parametrize(
    "resource, write_id, read_id",
    [(r, w, rd) for r, (w, rd) in _AGENT_READ_WRITE_PAIRS.items()],
)
def test_agent_writable_resource_has_agent_read(
    resource: str, write_id: str, read_id: str
) -> None:
    registry = build_registry()
    assert write_id in registry, f"{resource}: write tool {write_id!r} not registered."
    assert read_id in registry, (
        f"{resource}: writable via {write_id!r} but no paired MCP read {read_id!r} — "
        "an agent cannot read back what it can write (DF4-2)."
    )
