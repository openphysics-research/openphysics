"""OpenCode envelope translator.

Maps the envelopes the two packaged plugins write on stdin — the OpenCode 1
shim (``hooks/_shim/opencode/plugin.ts``) and the OpenCode 2 plugin
(``hooks/_shim/opencode/v2/server.ts``) — to the shared
:class:`~openphysics.hooks._envelope.NormalizedEnvelope`. Both write one
envelope shape, so this translator has no per-major arm. Declares Layer-1
(input-injection) support for the PreToolUse strategy: on OpenCode 1
``tool.execute.before`` hands the plugin the very ``args`` object
``MCP.convertTool`` then forwards to ``client.callTool``, and on OpenCode 2
``execute.before`` hands it the tool event's ``input``, which the tool runs on
after the hook; either way a key written onto it reaches the OpenPhysics
server.

Two things differ from the Codex and Claude Code translators.

**Tool names.** OpenCode surfaces an MCP tool as ``<server>_<tool>`` with every
character outside ``[A-Za-z0-9_-]`` replaced by ``_``
(``mcp/catalog.ts:117-119``), so ``comm.get_brief`` arrives as
``openphysics_comm_get_brief`` — not the ``mcp__openphysics__…`` form the other
two harnesses match on.

**The subagent id.** ``agent_id`` first, ``session_id`` as the fallback —
identical to ``claude_code.py`` and ``codex.py``, and deliberately so. Those two
omit ``agent_id`` outside a subagent, so their fallback injects the main
thread's own id; OpenCode's plugins set ``agent_id`` on every attributed call, so
the fallback is rarely reached, and it is here to keep one behavior across three
harnesses rather than three. Leaving a main thread's attribution call unstamped
is not the neutral option it looks like: the daemon resolves a missing id to the
latest open id-less binding, so an unstamped main-thread call would be
attributed to whichever subagent last bound the shared slot.

**File paths.** On OpenCode 1 the file tools are mutually exclusive by model id
(``tool/registry.ts:297-300``): GPT-family ids other than ``oss``/``gpt-4``
register ``apply_patch`` only, every other model registers ``write``/``edit``.
``write``/``edit`` carry one path in ``args.filePath``; ``apply_patch`` takes
only a patch text and reports the paths it touched in
``tool_result.metadata.files[]``, which is why one event can carry several.
OpenCode 2's file tools are ``write``, ``edit`` and ``patch``, and the
OpenCode 2 plugin renders their paths into the same two fields (``tool_input.filePath`` for ``write`` and ``edit``,
``tool_result.metadata.files[].filePath`` for ``patch``), absolute.
"""

from __future__ import annotations

from typing import Any, Literal

from .._envelope import NormalizedEnvelope


def pre_call_strategy() -> Literal["updated_input", "noop"]:
    return "updated_input"


def pre_call_payload(
    tool_input: dict[str, Any],
    subagent_session_id: str,
    param: str = "subagent_session_id",
) -> dict[str, Any]:
    """Build the OpenCode PreToolUse hook output.

    The shape is Claude Code's rewrite-only one: OpenCode has no
    permission decision to make here (neither plugin is a permission hook), so
    ``hookSpecificOutput.updatedInput`` is the whole payload. The OpenCode 1
    shim applies it onto ``output.args`` **key by key** — OpenCode 1 passes one
    shared output object to every plugin hook and ignores what a hook returns
    (``plugin/index.ts:284-297``), so an in-place write lands and a reassignment
    is dropped. The OpenCode 2 plugin applies it key by key onto the tool
    event's ``input``, which the tool reads after the hook.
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


def _patched_file_paths(result: Any) -> tuple[str, ...]:
    """Paths out of a result's ``metadata.files[]`` (``apply_patch`` on
    OpenCode 1, ``patch`` as the OpenCode 2 plugin renders it)."""
    if not isinstance(result, dict):
        return ()
    metadata = result.get("metadata")
    if not isinstance(metadata, dict):
        return ()
    files = metadata.get("files")
    if not isinstance(files, list):
        return ()
    paths: list[str] = []
    for entry in files:
        if not isinstance(entry, dict):
            continue
        value = entry.get("filePath")
        if isinstance(value, str) and value:
            paths.append(value)
    return tuple(paths)


def file_paths(tool_input: dict[str, Any], tool_result: Any) -> tuple[str, ...]:
    """Every path one after-hook event (``tool.execute.after`` on OpenCode 1,
    ``execute.after`` on OpenCode 2) wrote.

    ``tool_input.filePath`` first: ``write`` and ``edit`` carry it on both
    majors, and it is the path the tool was *asked* for rather than one
    recovered from a result shape. Only when the input names no path —
    ``apply_patch`` and ``patch``, whose sole argument is the patch text — does
    the result's ``metadata.files[]`` answer.
    """
    value = tool_input.get("filePath")
    if isinstance(value, str) and value:
        return (value,)
    return _patched_file_paths(tool_result)


def translate(raw: dict[str, Any]) -> NormalizedEnvelope:
    event = raw.get("hook_event_name") or raw.get("event") or ""
    if event not in {"PreToolUse", "PostToolUse"}:
        raise ValueError(
            f"opencode envelope: unsupported hook_event_name {event!r}."
        )
    tool_input = raw.get("tool_input") or {}
    if not isinstance(tool_input, dict):
        tool_input = {}
    paths = file_paths(tool_input, raw.get("tool_result"))
    subagent_id = raw.get("agent_id") or raw.get("session_id")
    return NormalizedEnvelope(
        event=event,  # type: ignore[arg-type]
        tool_name=str(raw.get("tool_name") or ""),
        tool_input=dict(tool_input),
        file_path=paths[0] if paths else None,
        file_paths=paths,
        subagent_session_id=str(subagent_id) if subagent_id else None,
        occurred_at=raw.get("timestamp"),
        cwd=raw.get("cwd"),
    )
