"""Unit tests for :mod:`openphysics.hooks.pre_call`.

Exercises the Layer-1 ``updated_input`` strategy (Claude Code, Codex):
stdout is the ``hookSpecificOutput.updatedInput`` payload with the
per-subagent identifier merged into the tool input. The ``noop``
strategy used on a strictly-sequential, id-less harness
has no observable behavior — the hook exits 0 with empty stdout.
"""

from __future__ import annotations

import io
import json
import subprocess
import sys

import pytest

from pathlib import Path

from openphysics.hooks import pre_call
from openphysics.hooks import _envelopes
from openphysics.hooks._envelopes import load_translator, load_translator_or_report


def _run(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
         envelope: dict, *args: str) -> tuple[int, str]:
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(envelope)))
    monkeypatch.setattr("sys.stdin.isatty", lambda: False, raising=False)
    code = pre_call.main(list(args))
    captured = capsys.readouterr()
    return code, captured.out


def test_layer1_claude_code_emits_updated_input(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    envelope = {
        "hook_event_name": "PreToolUse",
        "tool_name": "mcp__openphysics__comm_get_brief",
        "tool_input": {"brief_id": "brief-1"},
        "agent_id": "agent-A",
        "session_id": "parent",
    }
    code, out = _run(monkeypatch, capsys, envelope, "--harness", "claude_code")
    assert code == 0
    parsed = json.loads(out)
    assert parsed["hookSpecificOutput"]["hookEventName"] == "PreToolUse"
    updated = parsed["hookSpecificOutput"]["updatedInput"]
    assert updated == {"brief_id": "brief-1", "subagent_session_id": "agent-A"}


def test_layer1_falls_back_to_session_id_when_no_agent_id(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    envelope = {
        "hook_event_name": "PreToolUse",
        "tool_name": "mcp__openphysics__comm_write_report",
        "tool_input": {"payload": {}},
        "session_id": "main-thread",
    }
    code, out = _run(monkeypatch, capsys, envelope, "--harness", "claude_code")
    assert code == 0
    parsed = json.loads(out)
    updated = parsed["hookSpecificOutput"]["updatedInput"]
    assert updated["subagent_session_id"] == "main-thread"


def test_layer1_exits_silently_when_no_subagent_id_in_envelope(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    envelope = {
        "hook_event_name": "PreToolUse",
        "tool_name": "mcp__openphysics__comm_get_brief",
        "tool_input": {"brief_id": "brief-1"},
    }
    code, out = _run(monkeypatch, capsys, envelope, "--harness", "claude_code")
    assert code == 0
    assert out == ""


def test_layer1_codex_emits_updated_input_with_permission_decision(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Per Codex's hooks API
    (https://developers.openai.com/codex/hooks): returning ``updatedInput``
    without ``permissionDecision: "allow"`` is reported as an error and
    the rewrite is silently dropped. The Codex translator must include
    ``permissionDecision`` so Layer-1 attribution actually applies.
    """
    envelope = {
        "hook_event_name": "PreToolUse",
        "tool_name": "mcp__openphysics__comm_get_brief",
        "tool_input": {"brief_id": "brief-1"},
        "agent_id": "codex-agent-A",
    }
    code, out = _run(monkeypatch, capsys, envelope, "--harness", "codex")
    assert code == 0
    parsed = json.loads(out)
    assert parsed["hookSpecificOutput"]["hookEventName"] == "PreToolUse"
    assert parsed["hookSpecificOutput"]["permissionDecision"] == "allow"
    updated = parsed["hookSpecificOutput"]["updatedInput"]
    assert updated == {
        "brief_id": "brief-1",
        "subagent_session_id": "codex-agent-A",
    }


def test_layer1_claude_code_omits_permission_decision(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Claude Code pre-allows the OpenPhysics MCP server in
    ``settings.local.json`` (`providers/claude_code/adapter.py`
    `_write_claude_settings`), so the hook output uses the rewrite-only
    shape and omits ``permissionDecision`` to preserve the existing
    contract.
    """
    envelope = {
        "hook_event_name": "PreToolUse",
        "tool_name": "mcp__openphysics__comm_get_brief",
        "tool_input": {"brief_id": "brief-1"},
        "agent_id": "agent-A",
    }
    code, out = _run(monkeypatch, capsys, envelope, "--harness", "claude_code")
    assert code == 0
    parsed = json.loads(out)
    assert "permissionDecision" not in parsed["hookSpecificOutput"]


def test_unknown_harness_exits_zero() -> None:
    """A settings file naming a retired harness must not fail the turn.

    Hooks exit 0 always (`hooks-and-scripts.md` §"v0.1 Hook Registry"). A
    stale registration naming a harness with no translator previously left the
    load-bearing PreToolUse hook exiting nonzero on every attribution-tool call.
    """
    from openphysics.hooks import log_write, pre_call

    for module in (pre_call, log_write):
        completed = subprocess.run(
            [sys.executable, "-m", module.__name__, "--harness", "no-such-harness"],
            input="{}",
            capture_output=True,
            text=True,
        )
        assert completed.returncode == 0, (
            f"{module.__name__} exited {completed.returncode} on an unknown "
            f"harness; stderr={completed.stderr!r}"
        )


class TestBrokenTranslatorIsNotAnUnknownHarness:
    """A missing dependency *inside* a real translator must not look like an
    unretired harness.

    ``load_translator`` caught bare ``ModuleNotFoundError``, so a genuine
    breakage in the Claude Code translator returned ``None`` and silently
    disabled the load-bearing PreToolUse hook, indistinguishable from a harness
    nobody supports.
    """

    @staticmethod
    def _plant(tmp_path, body: str, *, suffix: str = "") -> str:
        """Write a translator module into the real package and return its name.

        The package directory is shared repo state, not tmp_path: tests that
        plant concurrently (xdist workers running two parametrizations of one
        test) must pass a distinct ``suffix`` or they race on one file —
        deleting it mid-import under the other worker's subprocess.
        """
        pkg = Path(_envelopes.__file__).parent
        name = f"probe_broken_translator{suffix}"
        target = pkg / f"{name}.py"
        target.write_text(body)
        return name, target

    def test_unknown_harness_is_a_silent_no_op(self) -> None:
        assert load_translator("no_such_harness_xyz") is None

    def test_a_broken_dependency_propagates(self, tmp_path) -> None:
        name, target = self._plant(
            tmp_path, "import definitely_not_a_real_package_xyz\n"
        )
        try:
            with pytest.raises(ModuleNotFoundError) as excinfo:
                load_translator(name)
            # The failure names the *dependency*, not the translator — which is
            # exactly what distinguishes it from an unknown harness.
            assert excinfo.value.name == "definitely_not_a_real_package_xyz"
        finally:
            target.unlink()

    def test_the_hook_still_exits_zero_and_says_why(self, tmp_path, capsys) -> None:
        """Hooks exit 0 always; the breakage is reported, not raised."""
        name, target = self._plant(
            tmp_path, "import definitely_not_a_real_package_xyz\n"
        )
        try:
            assert load_translator_or_report(name) is None
            assert "failed to import" in capsys.readouterr().err
        finally:
            target.unlink()

    def test_unknown_harness_reports_nothing(self, capsys) -> None:
        assert load_translator_or_report("no_such_harness_xyz") is None
        assert capsys.readouterr().err == ""

    @pytest.mark.parametrize("module", ["pre_call", "log_write"])
    def test_process_exits_zero_with_a_broken_translator(self, tmp_path, module) -> None:
        """Process-level check: no shell wrapper backstops these hooks, so the
        exit-0-always contract has to hold in ``main`` itself."""
        name, target = self._plant(
            tmp_path, "import definitely_not_a_real_package_xyz\n", suffix=f"_{module}"
        )
        try:
            proc = subprocess.run(
                [sys.executable, "-m", f"openphysics.hooks.{module}",
                 "--harness", name],
                input=json.dumps({"session_id": "x", "cwd": str(tmp_path)}),
                capture_output=True,
                text=True,
            )
            assert proc.returncode == 0, proc.stderr
            assert "failed to import" in proc.stderr
        finally:
            target.unlink()
