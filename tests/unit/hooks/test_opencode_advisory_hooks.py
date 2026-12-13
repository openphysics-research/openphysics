"""Every hook module the OpenCode shim spawns, fed the envelope the shim writes.

The shim is a translator: it never decides anything the modules decide. What has
to hold is that the envelope it emits is one the shared modules already read —
the harness-neutral vocabulary Codex and Claude Code use, plus OpenCode's own
``parent_session_id`` / ``call_id`` / ``tool_result``. These envelopes are copied
from the shapes the shim builds (``hooks/_shim/opencode/plugin.ts``) against the
events Phase 0 recorded live.

Mirrors ``test_codex_advisory_hooks.py``, and covers the two load-bearing
modules too, since on OpenCode all seven arrive through one seam.
"""

from __future__ import annotations

import io
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

from openphysics.hooks import (
    log_write,
    main_identity,
    pre_call,
    session_read_reminder,
    subagent_stop,
    turn_end,
    turn_start,
)
from openphysics.store import ensure_project


HARNESS = ["--harness", "opencode"]


def _feed_stdin(monkeypatch: Any, payload: dict[str, Any]) -> None:
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(payload)))
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False, raising=False)


def _base(session_id: str, parent: str | None = None) -> dict[str, Any]:
    return {
        "harness": "opencode",
        "session_id": session_id,
        "parent_session_id": parent,
        "cwd": "/work/proj",
        "timestamp": "2026-09-02T12:00:00Z",
    }


# --- Layer 1 -----------------------------------------------------------------


def test_pre_call_stamps_a_child_sessions_attribution_call(
    monkeypatch: Any, capsys: Any
) -> None:
    _feed_stdin(
        monkeypatch,
        {
            **_base("ses_child", "ses_main"),
            "hook_event_name": "PreToolUse",
            "tool_name": "openphysics_comm_get_brief",
            "tool_input": {"role": "calculator"},
            "call_id": "call_1",
            "agent_id": "ses_child",
        },
    )
    assert pre_call.main(HARNESS) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["hookSpecificOutput"]["updatedInput"] == {
        "role": "calculator",
        "subagent_session_id": "ses_child",
    }


def test_pre_call_stamps_workflow_get_status_with_the_session_parameter(
    monkeypatch: Any, capsys: Any
) -> None:
    """The identity family keys the caller's own serve cursor, so the parameter
    name differs even though the envelope field does not."""
    _feed_stdin(
        monkeypatch,
        {
            **_base("ses_main"),
            "hook_event_name": "PreToolUse",
            "tool_name": "openphysics_workflow_get_status",
            "tool_input": {"role_set": "orchestrator"},
            "agent_id": "ses_main",
        },
    )
    assert pre_call.main(HARNESS) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["hookSpecificOutput"]["updatedInput"] == {
        "role_set": "orchestrator",
        "session_id": "ses_main",
    }


def test_pre_call_stamps_a_main_threads_own_attribution_call(
    monkeypatch: Any, capsys: Any
) -> None:
    """The main thread's own id, exactly as Claude Code and Codex inject it.

    Leaving it unstamped is worse than stamping it: the daemon resolves a
    missing id to the latest open id-less binding, so the call would be
    attributed to whichever subagent last bound the shared slot.
    """
    _feed_stdin(
        monkeypatch,
        {
            **_base("ses_main"),
            "hook_event_name": "PreToolUse",
            "tool_name": "openphysics_graph_judge_node",
            "tool_input": {"node_id": "n1"},
            "agent_id": "ses_main",
        },
    )
    assert pre_call.main(HARNESS) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["hookSpecificOutput"]["updatedInput"] == {
        "node_id": "n1",
        "subagent_session_id": "ses_main",
    }


# --- log_write ---------------------------------------------------------------


def _log_write_envelope(project_root: Path, **overrides: Any) -> dict[str, Any]:
    envelope = {
        **_base("ses_child", "ses_main"),
        "cwd": str(project_root),
        "hook_event_name": "PostToolUse",
        "agent_id": "ses_child",
    }
    envelope.update(overrides)
    return envelope


def test_log_write_records_a_write_arm_path(monkeypatch: Any, project_root: Path) -> None:
    store = ensure_project(project_root)
    _feed_stdin(
        monkeypatch,
        _log_write_envelope(
            project_root,
            tool_name="write",
            tool_input={"filePath": str(project_root / "notes.md"), "content": "x"},
            tool_result={"metadata": {"filepath": str(project_root / "notes.md")}},
        ),
    )
    assert log_write.main(HARNESS) == 0
    refs = [row["ref"] for row in store.list_session_artifacts("ses_child")]
    assert refs == [str(project_root / "notes.md")]


def test_log_write_records_every_path_an_apply_patch_touched(
    monkeypatch: Any, project_root: Path
) -> None:
    """The second arm. One ``apply_patch`` call can touch several files, and each
    is an artifact the closing report should be able to list."""
    store = ensure_project(project_root)
    first = str(project_root / "a.md")
    second = str(project_root / "b.md")
    _feed_stdin(
        monkeypatch,
        _log_write_envelope(
            project_root,
            tool_name="apply_patch",
            tool_input={"patchText": "*** Begin Patch\n*** End Patch"},
            tool_result={
                "metadata": {
                    "files": [
                        {"filePath": first, "relativePath": "a.md", "type": "update"},
                        {"filePath": second, "relativePath": "b.md", "type": "add"},
                    ]
                }
            },
        ),
    )
    assert log_write.main(HARNESS) == 0
    refs = [row["ref"] for row in store.list_session_artifacts("ses_child")]
    assert refs == [first, second]


# --- band 3 ------------------------------------------------------------------


def test_main_identity_reads_the_role_off_the_tool_arguments(monkeypatch: Any) -> None:
    captured: dict[str, Any] = {}
    monkeypatch.setattr(
        main_identity,
        "post_to_daemon",
        lambda path, payload, *, cwd_hint: captured.update(
            path=path, payload=payload, cwd_hint=cwd_hint
        ),
    )
    _feed_stdin(
        monkeypatch,
        {
            **_base("ses_main"),
            "hook_event_name": "PreToolUse",
            "tool_name": "openphysics_workflow_get_status",
            "tool_input": {"role_set": "assistant"},
            "agent_id": "ses_main",
        },
    )
    assert main_identity.main(HARNESS) == 0
    assert captured["path"] == "/session/identity"
    assert captured["payload"]["session_id"] == "ses_main"
    assert captured["payload"]["role_set"] == "assistant"
    assert captured["cwd_hint"] == "/work/proj"


def test_main_identity_ignores_any_other_tool(monkeypatch: Any) -> None:
    """The shim scopes the matcher; the module's own name guard is the backstop,
    and it has to recognise OpenCode's surfaced form."""
    posted: list[Any] = []
    monkeypatch.setattr(
        main_identity, "post_to_daemon", lambda *a, **k: posted.append((a, k))
    )
    _feed_stdin(
        monkeypatch,
        {
            **_base("ses_main"),
            "tool_name": "openphysics_comm_write_report",
            "tool_input": {"role_set": "assistant"},
        },
    )
    assert main_identity.main(HARNESS) == 0
    assert posted == []


def test_turn_start_reads_a_chat_message_envelope(monkeypatch: Any) -> None:
    captured: dict[str, Any] = {}
    monkeypatch.setattr(
        turn_start,
        "post_to_daemon",
        lambda path, payload, *, cwd_hint: captured.update(
            path=path, payload=payload, cwd_hint=cwd_hint
        ),
    )
    _feed_stdin(monkeypatch, _base("ses_main"))
    assert turn_start.main(HARNESS) == 0
    assert captured["path"] == "/session/turn-start"
    assert captured["payload"] == {
        "session_id": "ses_main",
        "occurred_at": "2026-09-02T12:00:00Z",
    }
    assert captured["cwd_hint"] == "/work/proj"


def test_turn_end_reads_a_parentless_idle_envelope(monkeypatch: Any) -> None:
    captured: dict[str, Any] = {}
    monkeypatch.setattr(
        turn_end,
        "post_to_daemon",
        lambda path, payload, *, cwd_hint: captured.update(
            path=path, payload=payload, cwd_hint=cwd_hint
        ),
    )
    _feed_stdin(monkeypatch, _base("ses_main"))
    assert turn_end.main(HARNESS) == 0
    assert captured["path"] == "/session/turn-end"
    assert captured["payload"] == {"session_id": "ses_main"}


def test_subagent_stop_reports_the_child_session_not_its_parent(
    monkeypatch: Any,
) -> None:
    """OpenCode's idle event fires on the child itself, so the shim sets
    ``agent_id`` to that child's own id — and the module must prefer it over the
    ``session_id`` beside it, which names the same session here but would name
    the parent on a harness that fired the event upward."""
    captured: dict[str, Any] = {}
    monkeypatch.setattr(
        subagent_stop,
        "post_to_daemon",
        lambda path, payload, *, cwd_hint: captured.update(
            path=path, payload=payload, cwd_hint=cwd_hint
        ),
    )
    _feed_stdin(
        monkeypatch, {**_base("ses_child", "ses_main"), "agent_id": "ses_child"}
    )
    assert subagent_stop.main(HARNESS) == 0
    assert captured["path"] == "/subagent/stop"
    assert captured["payload"]["subagent_session_id"] == "ses_child"
    assert captured["payload"]["occurred_at"] == "2026-09-02T12:00:00Z"


def test_the_read_reminder_answers_with_the_text_the_shim_pushes(
    monkeypatch: Any, capsys: Any, project_root: Path
) -> None:
    """The shim reads ``hookSpecificOutput.additionalContext`` and makes it the
    ``text`` of the part it pushes onto the turn's parts."""
    ensure_project(project_root)
    _feed_stdin(monkeypatch, {**_base("ses_main"), "cwd": str(project_root)})
    assert session_read_reminder.main(HARNESS) == 0
    payload = json.loads(capsys.readouterr().out)
    text = payload["hookSpecificOutput"]["additionalContext"]
    assert isinstance(text, str) and text


def test_the_read_reminder_is_silent_outside_a_project(
    monkeypatch: Any, capsys: Any, tmp_path: Path
) -> None:
    _feed_stdin(monkeypatch, {**_base("ses_main"), "cwd": str(tmp_path)})
    assert session_read_reminder.main(HARNESS) == 0
    assert capsys.readouterr().out == ""


def test_the_exact_command_line_the_shim_spawns_runs_for_real() -> None:
    """Everything above calls ``main()`` in-process. This runs the argv the shim
    actually builds — module path, flag spelling, stdin, stdout — because a
    module that answers a Python caller and not ``-m`` would fail only in
    OpenCode."""
    envelope = {
        **_base("ses_child", "ses_main"),
        "hook_event_name": "PreToolUse",
        "tool_name": "openphysics_comm_write_report",
        "tool_input": {"summary": "done"},
        "agent_id": "ses_child",
    }
    proc = subprocess.run(
        [sys.executable, "-m", "openphysics.hooks.pre_call", "--harness", "opencode"],
        input=json.dumps(envelope),
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert proc.returncode == 0, proc.stderr
    updated = json.loads(proc.stdout)["hookSpecificOutput"]["updatedInput"]
    assert updated["subagent_session_id"] == "ses_child"
