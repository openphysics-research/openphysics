"""Main-thread identity hook — observe-only PreToolUse on ``workflow.get_status``.

A main agent thread (orchestrator / assistant) declares its role to the daemon by
the ``role_set`` argument it passes to ``workflow.get_status``. This hook reads
``(session_id, role_set)`` off the PreToolUse envelope and posts it to
``POST /session/identity``, where the daemon born-certain-binds the thread's
identity (``agent_sessions.session_kind='main'``, ``role_attribution=role_set``).

Unlike ``pre_call`` this is *not* an input-injection hook — it observes and posts,
never rewriting the tool call. The MCP-server transport is session-anonymous at
the subagent granularity (and, on a global Codex server, workspace-anonymous too);
this hook recovers the main thread's identity from the call argument and its
workspace from ``cwd``.

Hooks must not block the underlying tool call — exit 0 always.

Usage:

    python -P -m openphysics.hooks.main_identity --harness claude_code
"""

from __future__ import annotations

import argparse
import json
import sys

from ._post import post_to_daemon


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="OpenPhysics main-thread identity hook.")
    parser.add_argument("--harness", required=True)
    parser.parse_args(argv)
    try:
        raw = json.load(sys.stdin) if not sys.stdin.isatty() else {}
    except json.JSONDecodeError:
        return 0
    if not isinstance(raw, dict):
        return 0

    session_id = raw.get("session_id")
    tool_name = raw.get("tool_name") or ""
    tool_input = raw.get("tool_input")
    role_set = tool_input.get("role_set") if isinstance(tool_input, dict) else None
    # The adapter scopes this hook's matcher to workflow.get_status; the
    # tool-name guard is belt-and-suspenders against a broader registration.
    if "workflow_get_status" not in tool_name:
        return 0
    if not (isinstance(session_id, str) and session_id):
        return 0
    if not (isinstance(role_set, str) and role_set):
        return 0

    post_to_daemon(
        "/session/identity",
        {
            "session_id": session_id,
            "role_set": role_set,
            "cwd": raw.get("cwd"),
            "occurred_at": raw.get("timestamp"),
        },
        cwd_hint=raw.get("cwd"),
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
