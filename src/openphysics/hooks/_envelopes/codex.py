"""Codex envelope translator.

Maps Codex's PreToolUse / PostToolUse stdin envelopes to the shared
``NormalizedEnvelope`` shape. Declares Layer-1 (input-injection) support
for the PreToolUse strategy.

Codex's ``SubagentHookContext`` exposes ``agent_id`` (+ ``agent_type``)
per subagent dispatched via ``Codex::spawn``; main-thread calls expose
only ``session_id``. Codex surfaces MCP tool names as
``mcp__openphysics__<safe_tool>`` where ``<safe_tool>`` is the canonical
MCP tool id with ``.`` replaced by ``_`` (matching the Anthropic /
Claude Code convention; Anthropic's tool-name regex
``[a-zA-Z0-9_-]{1,128}`` disallows dots).

**File paths.** Codex's file tool is ``apply_patch``. Its ``PostToolUse``
envelope carries ``tool_input: {"command": <the patch text>}`` and no path, so
the written paths are read off the patch (:func:`written_paths`). An envelope
whose input names ``file_path`` or ``notebook_path`` is read by that key. A
``PostToolUse`` input that holds neither a path nor a patch sets the envelope's
``unread_reason``, which the write hook logs; a patch that writes no file sets
none.
"""

from __future__ import annotations

import os
from itertools import islice
from typing import Any, Iterator, Literal

from .._envelope import NormalizedEnvelope


_FILE_PATH_KEYS = ("file_path", "notebook_path")

# The patch grammar of Codex's ``apply_patch`` (``apply-patch/src/parser.rs``).
_BEGIN_PATCH = "*** Begin Patch"
_END_PATCH = "*** End Patch"
_ADD_FILE = "*** Add File:"
_DELETE_FILE = "*** Delete File:"
_UPDATE_FILE = "*** Update File:"
_MOVE_TO = "*** Move to:"
_HEADERS = (_ADD_FILE, _DELETE_FILE, _UPDATE_FILE)

# How much of an input the warning for an unread event names: its first keys,
# each cut to a length, and the tool's name cut the same way.
_SHAPE_KEYS = 20
_SHAPE_CHARS = 64


def pre_call_strategy() -> Literal["updated_input", "noop"]:
    return "updated_input"


def pre_call_payload(
    tool_input: dict[str, Any],
    subagent_session_id: str,
    param: str = "subagent_session_id",
) -> dict[str, Any]:
    """Build the Codex PreToolUse hook output.

    Per Codex's published hooks API (`developers.openai.com/codex/hooks`),
    returning ``updatedInput`` requires ``permissionDecision: "allow"``;
    other ``updatedInput`` shapes are reported as errors and the
    rewrite is silently dropped. The OpenPhysics MCP write tools are
    daemon-owned and must always be allowed; auto-approving here is the
    intended behavior for the Layer-1 attribution path.
    """
    return {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "allow",
            "updatedInput": {
                **tool_input,
                param: subagent_session_id,
            },
        }
    }


def _strings(value: Any) -> Iterator[str]:
    """``value`` where it is a string, a list's strings each in turn."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, (list, tuple)):
        yield from (item for item in value if isinstance(item, str))


def _patch_candidates(tool_input: Any) -> Iterator[str]:
    """The strings of a hook's ``tool_input`` that may hold the patch, in the
    order they are tried: the input where it is a string or a list; a mapping's
    ``command`` first, then its other values in their order."""
    if isinstance(tool_input, dict):
        if "command" in tool_input:
            yield from _strings(tool_input["command"])
        for key, value in tool_input.items():
            if key != "command":
                yield from _strings(value)
    else:
        yield from _strings(tool_input)


def _header_path(line: str, marker: str) -> tuple[bool, str | None]:
    """Whether ``line`` is a ``marker`` line, and the path it names.

    The path is the rest of the line after the marker and one space, trailing
    whitespace removed; a marker with nothing after it names no path.
    """
    if not line.startswith(marker):
        return False, None
    rest = line[len(marker):]
    if not rest.strip():
        return True, None
    if not rest.startswith(" "):
        return False, None
    return True, rest[1:].rstrip() or None


def _file_header(line: str) -> tuple[str | None, str | None]:
    """The file header ``line`` is, as ``(marker, path)``, or ``(None, None)``."""
    for marker in _HEADERS:
        matched, path = _header_path(line, marker)
        if matched:
            return marker, path
    return None, None


def _ends_update_body(line: str) -> bool:
    """Whether ``line``, with its trailing whitespace removed, ends an update's
    body: a header or the patch's close, standing at column zero. Every other
    line of the body (context, ``+``, ``-``, ``@@``, ``*** End of File``, an
    empty line) is the file's."""
    stripped = line.rstrip()
    return stripped == _END_PATCH or _file_header(stripped)[0] is not None


def _resolve(path: str, cwd: str | None) -> str:
    """``path`` as the report resolves a ref: a relative path joined onto
    ``cwd``, then made real. With no ``cwd`` a relative path stays as written."""
    if not os.path.isabs(path):
        if cwd is None:
            return path
        path = os.path.join(cwd, path)
        if not os.path.isabs(path):
            return path
    try:
        return os.path.realpath(path)
    except (OSError, ValueError):
        # A path the host cannot look up (an embedded NUL) is normalized only.
        return os.path.normpath(path)


def _patched_paths(lines: list[str], start: int, cwd: str | None) -> tuple[str, ...]:
    """The files the patch opening at ``lines[start]`` leaves written, each once
    in the order of its first writing since it was last deleted.

    Outside an update's body a line is compared with the whitespace at both
    ends removed, so a header may be indented and a carriage return before the
    line feed is dropped; a line that is no header (an ``*** Environment ID:``
    line, an added file's ``+`` lines) is passed over. An update's body runs to
    the next header at column zero, and its first line may rename the file
    (``*** Move to:``). A deleted path, and a renamed file's old path, leave the
    list from that operation on.
    """
    written: dict[str, None] = {}
    count = len(lines)
    index = start + 1
    while index < count:
        line = lines[index].strip()
        index += 1
        if line == _END_PATCH:
            break
        marker, path = _file_header(line)
        if marker is None:
            continue
        target = _resolve(path, cwd) if path is not None else None
        if marker == _ADD_FILE:
            if target is not None:
                written.setdefault(target, None)
        elif marker == _DELETE_FILE:
            if target is not None:
                written.pop(target, None)
        else:
            moved: str | None = None
            if index < count:
                is_move, new_path = _header_path(lines[index].rstrip(), _MOVE_TO)
                if is_move:
                    index += 1
                    moved = _resolve(new_path, cwd) if new_path is not None else None
            while index < count and not _ends_update_body(lines[index]):
                index += 1
            if target is None:
                continue
            if moved is not None:
                written.pop(target, None)
                written.setdefault(moved, None)
            else:
                written.setdefault(target, None)
    return tuple(written)


def written_paths(tool_input: Any, cwd: Any) -> tuple[str, ...] | None:
    """The files an ``apply_patch`` call wrote, read off its patch, or ``None``
    where ``tool_input`` holds no patch.

    The patch is the first string of the input (:func:`_patch_candidates`)
    holding a line that reads ``*** Begin Patch`` once the whitespace at its
    ends is removed, so a patch wrapped in a here-document is read as well; an
    ``*** Environment ID:`` line may follow the opening. Each added or updated
    file is named once, a renamed file by its new path, and a path the patch
    deletes, or only deletes, is not named. A relative path is joined onto
    ``cwd``, and every path is made real; a ``cwd`` that is no string, or is
    empty, is none. Answers for every input and raises for none.
    """
    base = cwd if isinstance(cwd, str) and cwd else None
    for text in _patch_candidates(tool_input):
        lines = text.split("\n")
        start = next(
            (index for index, line in enumerate(lines) if line.strip() == _BEGIN_PATCH),
            None,
        )
        if start is not None:
            return _patched_paths(lines, start, base)
    return None


def _input_shape(tool_input: Any) -> str:
    """The keys of ``tool_input``, or its type where it is no mapping; never a
    value."""
    if tool_input is None:
        return "no input"
    if not isinstance(tool_input, dict):
        return f"an input of type {type(tool_input).__name__}"
    keys = [str(key)[:_SHAPE_CHARS] for key in islice(tool_input, _SHAPE_KEYS)]
    if not keys:
        return "an input with no keys"
    more = len(tool_input) - len(keys)
    return "input keys: " + ", ".join(keys) + (f" and {more} more" if more else "")


def _unread_reason(tool_name: Any, tool_input: Any) -> str:
    """The warning for a file tool's PostToolUse event whose input holds
    neither a path nor a patch."""
    name = str(tool_name or "")[:_SHAPE_CHARS]
    # The write hook's warning for a file-tool event it could not read
    return (
        f"Codex PostToolUse event for {name!r} names no written path and holds "
        f"no patch; nothing was recorded ({_input_shape(tool_input)})."
    )


def translate(raw: dict[str, Any]) -> NormalizedEnvelope:
    event = raw.get("hook_event_name") or raw.get("event") or ""
    if event not in {"PreToolUse", "PostToolUse"}:
        raise ValueError(
            f"codex envelope: unsupported hook_event_name {event!r}."
        )
    raw_input = raw.get("tool_input")
    tool_input = raw_input or {}
    if not isinstance(tool_input, dict):
        tool_input = {}
    file_path: str | None = None
    for key in _FILE_PATH_KEYS:
        value = tool_input.get(key)
        if isinstance(value, str) and value:
            file_path = value
            break
    file_paths: tuple[str, ...] = ()
    unread_reason: str | None = None
    if event == "PostToolUse" and file_path is None:
        patched = written_paths(raw_input, raw.get("cwd"))
        if patched is None:
            unread_reason = _unread_reason(raw.get("tool_name"), raw_input)
        elif patched:
            file_paths = patched
            file_path = patched[0]
    subagent_id = raw.get("agent_id") or raw.get("session_id")
    return NormalizedEnvelope(
        event=event,  # type: ignore[arg-type]
        tool_name=str(raw.get("tool_name") or ""),
        tool_input=dict(tool_input),
        file_path=file_path,
        file_paths=file_paths,
        subagent_session_id=str(subagent_id) if subagent_id else None,
        occurred_at=raw.get("timestamp"),
        cwd=raw.get("cwd"),
        unread_reason=unread_reason,
    )
