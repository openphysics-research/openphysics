"""Normalized hook envelope shared by every hook entry point.

Per-harness translators (``_envelopes/<harness>.py``) parse the raw
stdin JSON the harness ships and produce this shape. Hook entry points
(``pre_call.py``, ``log_write.py``) only ever see ``NormalizedEnvelope``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal


HookEvent = Literal["PreToolUse", "PostToolUse"]


@dataclass(slots=True)
class NormalizedEnvelope:
    event: HookEvent
    tool_name: str
    tool_input: dict[str, Any] = field(default_factory=dict)
    file_path: str | None = None
    #: Every path one PostToolUse event wrote, when the harness's file tool can
    #: touch more than one: OpenCode's ``apply_patch`` and ``patch`` report the
    #: files they touched in the result, and Codex's ``apply_patch`` names them
    #: in its patch text, so a single event carries a list. A translator that
    #: reads one path per call leaves this empty and ``file_path`` is the whole
    #: answer.
    file_paths: tuple[str, ...] = ()
    subagent_session_id: str | None = None
    occurred_at: str | None = None
    cwd: str | None = None
    #: Why a file tool's PostToolUse event names no written path, set where the
    #: translator could read none from it (an input that holds neither a path
    #: nor a patch). The write hook writes it to its log.
    unread_reason: str | None = None
