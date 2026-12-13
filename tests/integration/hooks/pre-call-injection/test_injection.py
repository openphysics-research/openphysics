"""End-to-end PreToolUse hook subprocess injection.

Runs ``python -m openphysics.hooks.pre_call --harness claude_code`` as a
real subprocess with a Claude-Code-shaped PreToolUse envelope on stdin
and asserts stdout is the expected ``hookSpecificOutput.updatedInput``
payload with ``subagent_session_id`` injected.

Covers ``comm.get_brief`` (binds the brief) and ``graph.store_prenode``
(derives the prenode's target attribution from that binding) — the two
ends of the attribution chain that must both receive the injected id.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest


@pytest.mark.parametrize(
    ("tool_name", "tool_input"),
    [
        ("mcp__openphysics__comm_get_brief", {"brief_id": "brief-7"}),
        (
            "mcp__openphysics__graph_store_prenode",
            {"label_stem": "kernel", "description": "d", "content": "c"},
        ),
    ],
)
def test_pre_call_hook_emits_updated_input_on_stdout(
    tool_name: str, tool_input: dict
) -> None:
    envelope = {
        "hook_event_name": "PreToolUse",
        "tool_name": tool_name,
        "tool_input": tool_input,
        "agent_id": "agent-A",
        "session_id": "parent",
    }
    env = {
        "PYTHONPATH": str(Path(__file__).resolve().parents[4] / "src"),
        "PATH": "/usr/bin:/bin",
    }
    result = subprocess.run(
        [sys.executable, "-m", "openphysics.hooks.pre_call", "--harness", "claude_code"],
        input=json.dumps(envelope),
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
    assert payload["hookSpecificOutput"]["hookEventName"] == "PreToolUse"
    updated = payload["hookSpecificOutput"]["updatedInput"]
    assert updated == {**tool_input, "subagent_session_id": "agent-A"}
