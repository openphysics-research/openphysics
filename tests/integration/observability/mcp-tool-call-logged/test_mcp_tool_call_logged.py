"""GUI #16: MCP-surface tool calls emit a tool_call audit-log entry.

BackendService._dispatch logs every daemon-side call, but MCP tool handlers call
backend components directly (not via _dispatch), so without instrumentation the
whole agent workflow (comm.* / lit.* / graph.*) leaves no tool_call trail in
openphysics.jsonl. The FastMCP wrapper mirrors the _dispatch audit on the MCP
boundary with ``surface="mcp"``.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

import pytest

from openphysics.errors import NotFoundError
from openphysics.logging import read_log_records
from openphysics.mcp.server import _wrap_for_fastmcp, build_registry
from openphysics.service import BackendService
from openphysics.store import ensure_project


def _wrapped(backend: BackendService, tool_id: str) -> Callable[..., Any]:
    metadata, handler = build_registry()[tool_id]
    # The wrapper is ``async def`` for every handler, so callers await it.
    return _wrap_for_fastmcp(metadata, handler, backend)


def _mcp_tool_calls(backend: BackendService) -> list[dict[str, Any]]:
    return [
        rec
        for rec in read_log_records(backend.paths)
        if rec.get("event") == "tool_call"
        and (rec.get("context") or {}).get("surface") == "mcp"
    ]


@pytest.mark.asyncio
async def test_successful_mcp_tool_call_is_logged(project_root: Path) -> None:
    ensure_project(project_root)
    backend = BackendService(project_root, process="mcp")

    await _wrapped(backend, "workflow.get_status")(role_set="orchestrator")

    calls = _mcp_tool_calls(backend)
    assert len(calls) == 1
    ctx = calls[0]["context"]
    assert ctx["method"] == "workflow.get_status"
    assert ctx["ok"] is True
    assert ctx["duration_ms"] >= 0
    assert ctx["project_root"] == str(backend.paths.root)


@pytest.mark.asyncio
async def test_failing_mcp_tool_call_logs_ok_false_and_error_type(
    project_root: Path,
) -> None:
    ensure_project(project_root)
    backend = BackendService(project_root, process="mcp")

    with pytest.raises(NotFoundError):
        await _wrapped(backend, "comm.get_brief")(
            brief_id="brief-does-not-exist", subagent_session_id="agent-xyz"
        )

    calls = _mcp_tool_calls(backend)
    assert len(calls) == 1
    ctx = calls[0]["context"]
    assert ctx["method"] == "comm.get_brief"
    assert ctx["ok"] is False
    assert ctx["error_type"] == "NotFoundError"
    # subagent_session_id is captured in the audit entry when the caller supplies it.
    assert ctx["subagent_session_id"] == "agent-xyz"
