"""OpenCode envelope translator — Layer-1 hook wiring.

Feeds the envelopes the packaged plugin shim writes through
``_envelopes/opencode.py`` and asserts each maps to the normalized shape
``pre_call.py`` / ``log_write.py`` consume. The envelope shapes here are the ones
Phase 0 measured on the live binary (``units/phase0.md`` §§ 1.1, 1.4): OpenCode's
surfaced ``<server>_<tool>`` names, ``args.filePath`` on ``write``/``edit``, and
``metadata.files[]`` on ``apply_patch``.

Mirrors ``test_codex_envelope_translator.py``.
"""

from __future__ import annotations

import pytest

from openphysics.hooks._envelopes import opencode


def test_pre_tool_use_envelope_from_a_child_session() -> None:
    raw = {
        "harness": "opencode",
        "hook_event_name": "PreToolUse",
        "tool_name": "openphysics_comm_get_brief",
        "tool_input": {"role": "calculator"},
        "session_id": "ses_child",
        "parent_session_id": "ses_main",
        "agent_id": "ses_child",
        "call_id": "call_1",
        "cwd": "/proj",
        "timestamp": "2026-09-02T12:00:00Z",
    }
    envelope = opencode.translate(raw)
    assert envelope.event == "PreToolUse"
    assert envelope.tool_name == "openphysics_comm_get_brief"
    assert envelope.subagent_session_id == "ses_child"
    assert envelope.tool_input == {"role": "calculator"}
    assert envelope.file_path is None
    assert envelope.file_paths == ()
    assert envelope.cwd == "/proj"
    assert envelope.occurred_at == "2026-09-02T12:00:00Z"


def test_a_missing_agent_id_falls_back_to_the_calling_session() -> None:
    """The same ``agent_id or session_id`` fallback Claude Code and Codex use.

    The shim stamps every attributed call, so this is rarely reached; it is here
    so the three harnesses inject one value rather than three. An unstamped
    attribution call is not neutral — the daemon resolves a missing id to the
    latest open id-less binding, so it would land on a stray subagent's brief.
    """
    raw = {
        "hook_event_name": "PreToolUse",
        "tool_name": "openphysics_graph_judge_node",
        "tool_input": {"node_id": "n1"},
        "session_id": "ses_main",
        "parent_session_id": None,
    }
    envelope = opencode.translate(raw)
    assert envelope.subagent_session_id == "ses_main"


def test_an_envelope_naming_no_session_at_all_stamps_nothing() -> None:
    envelope = opencode.translate(
        {
            "hook_event_name": "PreToolUse",
            "tool_name": "openphysics_graph_judge_node",
            "tool_input": {},
        }
    )
    assert envelope.subagent_session_id is None


def test_identity_family_stamps_the_calling_threads_own_id() -> None:
    """``workflow.get_status`` takes the caller's own session id; the shim sets
    ``agent_id`` for it on any session, and ``pre_call`` picks the parameter
    name from the tool."""
    raw = {
        "hook_event_name": "PreToolUse",
        "tool_name": "openphysics_workflow_get_status",
        "tool_input": {"role_set": "orchestrator"},
        "session_id": "ses_main",
        "parent_session_id": None,
        "agent_id": "ses_main",
    }
    envelope = opencode.translate(raw)
    assert envelope.subagent_session_id == "ses_main"


def test_post_tool_use_write_takes_the_path_from_args() -> None:
    raw = {
        "hook_event_name": "PostToolUse",
        "tool_name": "write",
        "tool_input": {"filePath": "/proj/src/created.txt", "content": "x"},
        "tool_result": {
            "title": "created.txt",
            "metadata": {"filepath": "/proj/src/created.txt", "exists": False},
        },
        "session_id": "ses_child",
        "agent_id": "ses_child",
        "cwd": "/proj",
    }
    envelope = opencode.translate(raw)
    assert envelope.event == "PostToolUse"
    assert envelope.file_path == "/proj/src/created.txt"
    assert envelope.file_paths == ("/proj/src/created.txt",)
    assert envelope.subagent_session_id == "ses_child"


def test_post_tool_use_edit_takes_the_path_from_args() -> None:
    raw = {
        "hook_event_name": "PostToolUse",
        "tool_name": "edit",
        "tool_input": {
            "filePath": "/proj/src/seed.txt",
            "oldString": "a",
            "newString": "b",
        },
        "tool_result": {"metadata": {"filediff": {"file": "/proj/src/seed.txt"}}},
        "agent_id": "ses_main",
    }
    envelope = opencode.translate(raw)
    assert envelope.file_paths == ("/proj/src/seed.txt",)


def test_apply_patch_takes_every_path_from_the_result_metadata() -> None:
    """``apply_patch``'s only argument is the patch text; its touched paths come
    back in ``metadata.files[]``, and one call can touch several."""
    raw = {
        "hook_event_name": "PostToolUse",
        "tool_name": "apply_patch",
        "tool_input": {"patchText": "*** Begin Patch\n*** End Patch"},
        "tool_result": {
            "title": "Success. Updated the following files:\nM src/seed.txt",
            "metadata": {
                "files": [
                    {
                        "filePath": "/proj/src/seed.txt",
                        "relativePath": "src/seed.txt",
                        "type": "update",
                    },
                    {
                        "filePath": "/proj/literature/paper/note.md",
                        "relativePath": "literature/paper/note.md",
                        "type": "add",
                    },
                ]
            },
        },
        "agent_id": "ses_child",
    }
    envelope = opencode.translate(raw)
    assert envelope.file_paths == (
        "/proj/src/seed.txt",
        "/proj/literature/paper/note.md",
    )
    assert envelope.file_path == "/proj/src/seed.txt"


def test_apply_patch_without_result_metadata_yields_no_paths() -> None:
    """An MCP tool's ``tool.execute.after`` carries neither ``metadata`` nor
    ``title`` (``mcp/catalog.ts convertTool`` sets neither), so a translator that
    assumed metadata would raise on every MCP call."""
    envelope = opencode.translate(
        {
            "hook_event_name": "PostToolUse",
            "tool_name": "apply_patch",
            "tool_input": {"patchText": ""},
            "tool_result": {},
            "agent_id": "ses_child",
        }
    )
    assert envelope.file_paths == ()
    assert envelope.file_path is None


def test_unsupported_event_is_rejected() -> None:
    with pytest.raises(ValueError):
        opencode.translate({"hook_event_name": "SessionStart"})


def test_pre_call_payload_is_the_rewrite_only_shape() -> None:
    """The shim applies ``updatedInput`` key by key onto ``output.args``; there is
    no permission decision to make, so the payload is Claude Code's shape."""
    payload = opencode.pre_call_payload({"role": "calculator"}, "ses_child")
    assert payload == {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "updatedInput": {"role": "calculator", "subagent_session_id": "ses_child"},
        }
    }


def test_pre_call_declares_input_injection() -> None:
    assert opencode.pre_call_strategy() == "updated_input"
