"""Claude Code envelope translator.

Maps Claude Code's PreToolUse / PostToolUse stdin envelopes to the
shared ``NormalizedEnvelope`` shape. Declares Layer-1 (input-injection)
support for the PreToolUse strategy.

Reference: Claude Code hooks docs — ``session_id`` is the parent thread
id, ``agent_id`` is set per subagent dispatched via the Task tool
(absent / equal to ``session_id`` on the main thread). ``tool_name``
for OpenPhysics MCP tools comes through as
``mcp__openphysics__<safe_tool>`` where ``<safe_tool>`` is the
canonical MCP tool id with ``.`` replaced by ``_`` (Anthropic's
tool-name regex ``[a-zA-Z0-9_-]{1,128}`` disallows the dot).
"""

from __future__ import annotations

from typing import Any, Literal

from .._envelope import NormalizedEnvelope


_FILE_PATH_KEYS = ("file_path", "notebook_path")


def pre_call_strategy() -> Literal["updated_input", "noop"]:
    return "updated_input"


def pre_call_payload(
    tool_input: dict[str, Any],
    subagent_session_id: str,
    param: str = "subagent_session_id",
) -> dict[str, Any]:
    """Build the Claude Code PreToolUse hook output.

    Claude Code consumes ``hookSpecificOutput.updatedInput`` for input
    rewrite. ``permissionDecision`` is not required here because the
    OpenPhysics MCP write tools are pre-allowed via ``mcp__openphysics``
    in ``.claude/settings.local.json`` (`providers/claude_code/adapter.py`
    `_write_claude_settings`), so the rewrite-only shape applies.
    """
    return {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "updatedInput": {
                **tool_input,
                param: subagent_session_id,
            },
        }
    }


def translate(raw: dict[str, Any]) -> NormalizedEnvelope:
    event = raw.get("hook_event_name") or raw.get("event") or ""
    if event not in {"PreToolUse", "PostToolUse"}:
        raise ValueError(
            f"claude_code envelope: unsupported hook_event_name {event!r}."
        )
    tool_input = raw.get("tool_input") or {}
    if not isinstance(tool_input, dict):
        tool_input = {}
    file_path: str | None = None
    for key in _FILE_PATH_KEYS:
        value = tool_input.get(key)
        if isinstance(value, str) and value:
            file_path = value
            break
    subagent_id = raw.get("agent_id") or raw.get("session_id")
    return NormalizedEnvelope(
        event=event,  # type: ignore[arg-type]
        tool_name=str(raw.get("tool_name") or ""),
        tool_input=dict(tool_input),
        file_path=file_path,
        subagent_session_id=str(subagent_id) if subagent_id else None,
        occurred_at=raw.get("timestamp"),
        cwd=raw.get("cwd"),
    )
