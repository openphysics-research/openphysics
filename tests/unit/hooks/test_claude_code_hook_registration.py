"""Claude Code hook registration writes the daemon's interpreter into
``.claude/settings.json`` (`architecture.md` §"Interpreter
propagation") and replaces stale OpenPhysics-owned entries in place.

Module-level constants are intentionally NOT asserted byte-exactly:
the interpreter path varies by environment. The contract is that the
rendered command begins with ``shlex.quote(sys.executable)`` and
dispatches to one of the OpenPhysics hook modules via ``-m``.
"""

from __future__ import annotations

import json
import shlex
import sys
from pathlib import Path

from openphysics.adapters.claude_code import (
    _hook_command,
    _merged_hook_entries,
    _write_claude_hooks_settings,
)


_HOOK_MODULES = (
    "openphysics.hooks.pre_call",
    "openphysics.hooks.log_write",
    "openphysics.hooks.subagent_stop",
)


def test_hook_command_uses_daemon_interpreter() -> None:
    command = _hook_command("openphysics.hooks.subagent_stop")
    expected_prefix = shlex.quote(sys.executable)
    assert command.startswith(expected_prefix + " ")
    assert "-m openphysics.hooks.subagent_stop" in command
    assert command.endswith("--harness claude_code")


def test_write_claude_hooks_settings_registers_all_hooks(
    tmp_path: Path,
) -> None:
    _write_claude_hooks_settings(tmp_path)
    settings = json.loads(
        (tmp_path / ".claude" / "settings.json").read_text(encoding="utf-8")
    )
    hooks = settings["hooks"]

    def _commands(surface: str) -> list[str]:
        # Flatten every handler in every entry — a surface may carry more than one
        # OpenPhysics handler in a single matcher group (PreToolUse: pre_call +
        # main_identity; UserPromptSubmit: turn_start + session_read_reminder).
        return [
            hook["command"]
            for entry in hooks.get(surface, [])
            for hook in entry.get("hooks", [])
        ]

    interp = shlex.quote(sys.executable)
    all_commands = [cmd for surface in hooks for cmd in _commands(surface)]
    assert all_commands
    assert all(cmd.startswith(interp + " ") for cmd in all_commands)

    # PreToolUse carries two OpenPhysics-owned entries: comm_* input injection
    # (pre_call) and observe-only main-thread identity capture on
    # workflow.get_status (main_identity).
    pre = _commands("PreToolUse")
    assert any("openphysics.hooks.pre_call" in cmd for cmd in pre)
    assert any("openphysics.hooks.main_identity" in cmd for cmd in pre)
    assert any("openphysics.hooks.log_write" in cmd for cmd in _commands("PostToolUse"))
    # UserPromptSubmit carries two OpenPhysics-owned handlers: turn-start liveness
    # (turn_start) and the fresh-project read reminder (session_read_reminder).
    ups = _commands("UserPromptSubmit")
    assert any("openphysics.hooks.turn_start" in cmd for cmd in ups)
    assert any("openphysics.hooks.session_read_reminder" in cmd for cmd in ups)
    assert any("openphysics.hooks.turn_end" in cmd for cmd in _commands("Stop"))
    assert any("openphysics.hooks.subagent_stop" in cmd for cmd in _commands("SubagentStop"))


def test_write_claude_hooks_settings_is_idempotent(tmp_path: Path) -> None:
    """Two consecutive renders against an empty .claude/ leave the file
    byte-identical and do not duplicate OpenPhysics entries.
    """
    _, hash_first = _write_claude_hooks_settings(tmp_path)
    _, hash_second = _write_claude_hooks_settings(tmp_path)
    assert hash_first == hash_second
    settings = json.loads(
        (tmp_path / ".claude" / "settings.json").read_text(encoding="utf-8")
    )
    # PreToolUse carries two OpenPhysics entries (pre_call + main_identity, distinct
    # matchers); the rest one entry each. UserPromptSubmit's single entry holds two
    # handlers (turn_start + session_read_reminder, same empty matcher).
    assert len(settings["hooks"]["PreToolUse"]) == 2
    for surface in ("PostToolUse", "UserPromptSubmit", "Stop", "SubagentStop"):
        assert len(settings["hooks"][surface]) == 1
    assert len(settings["hooks"]["UserPromptSubmit"][0]["hooks"]) == 2


def test_merged_hook_entries_replaces_stale_interpreter_path() -> None:
    """A pre-existing OpenPhysics entry whose command starts with a
    different interpreter (e.g. previous venv) is replaced in place,
    not preserved alongside the new entry.
    """
    stale = [
        {
            "matcher": "X",
            "hooks": [
                {
                    "type": "command",
                    "command": (
                        "/old/python -m openphysics.hooks.subagent_stop "
                        "--harness claude_code"
                    ),
                }
            ],
        }
    ]
    merged = _merged_hook_entries(
        stale, matcher="X", module="openphysics.hooks.subagent_stop"
    )
    assert len(merged) == 1
    only = merged[0]["hooks"][0]["command"]
    assert only.startswith(shlex.quote(sys.executable) + " ")
    assert "-m openphysics.hooks.subagent_stop" in only


def test_merged_hook_entries_preserves_user_hooks() -> None:
    """Entries that do not dispatch to an OpenPhysics hook module are
    left untouched so user-authored hooks survive regeneration.
    """
    user_entry = {
        "matcher": "Bash",
        "hooks": [{"type": "command", "command": "/usr/bin/my-audit-tool"}],
    }
    merged = _merged_hook_entries(
        [user_entry], matcher="X", module="openphysics.hooks.subagent_stop"
    )
    assert user_entry in merged
    op_entries = [
        e for e in merged
        if "openphysics.hooks.subagent_stop"
        in e["hooks"][0]["command"]
    ]
    assert len(op_entries) == 1


def test_merged_hook_entries_collapses_duplicate_stale_entries() -> None:
    """A settings file that already accumulated multiple OpenPhysics
    entries for the same module (e.g. left over from the old
    exact-equality matcher across interpreter changes) collapses to
    a single fresh entry.
    """
    duplicates = [
        {
            "matcher": "X",
            "hooks": [
                {
                    "type": "command",
                    "command": "/old/python -m openphysics.hooks.subagent_stop --harness claude_code",
                }
            ],
        },
        {
            "matcher": "X",
            "hooks": [
                {
                    "type": "command",
                    "command": "/other/python -m openphysics.hooks.subagent_stop --harness claude_code",
                }
            ],
        },
    ]
    merged = _merged_hook_entries(
        duplicates, matcher="X", module="openphysics.hooks.subagent_stop"
    )
    assert len(merged) == 1
    assert merged[0]["hooks"][0]["command"].startswith(
        shlex.quote(sys.executable) + " "
    )
