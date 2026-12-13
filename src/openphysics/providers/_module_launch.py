"""Recognize the MCP argument vector rendered before the safe-path flag."""

from typing import Any


MCP_SERVER_MODULE = "openphysics.mcp.server"


def legacy_mcp_args(args: Any) -> bool:
    return (
        isinstance(args, list)
        and len(args) == 4
        and args[:3] == ["-m", MCP_SERVER_MODULE, "--project-root"]
        and isinstance(args[3], str)
        and bool(args[3])
    )


def managed_mcp_args(args: Any) -> bool:
    return legacy_mcp_args(args) or (
        isinstance(args, list) and args[:1] == ["-P"] and legacy_mcp_args(args[1:])
    )
