"""MCP boundary for OpenPhysics — thin dispatcher + per-domain tool modules.

The split of the original monolithic ``server.py``
monolith. The dispatcher (:mod:`openphysics.mcp.server`) registers tools
declared in the per-domain modules listed below; the
:mod:`openphysics.mcp.registry` emits stable tool ids plus
prenode-specific / graph-walking / capability-owner classification for
composition-time gating.
"""
