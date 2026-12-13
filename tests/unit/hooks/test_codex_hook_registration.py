"""Codex hook registration writes the daemon's interpreter into
``~/.codex/config.toml`` — Layer-1 hook wiring.

The Codex adapter renders ``[[hooks]]`` array-of-tables entries that
invoke ``python -m openphysics.hooks.pre_call --harness codex`` on
OpenPhysics MCP write tools and ``python -m openphysics.hooks.log_write
--harness codex`` on ``Write`` / ``Edit`` / ``NotebookEdit``. Module-level
matchers are asserted byte-exact; the rendered command begins with
``shlex.quote(sys.executable)`` and dispatches via ``-m``.
"""

from __future__ import annotations

import json
import shlex
import sys
import tomllib
from pathlib import Path

import pytest

from openphysics.adapters.codex import (
    _MAIN_IDENTITY_MATCHER,
    _PRE_TOOL_USE_MATCHER,
    _POST_TOOL_USE_MATCHER,
    _STOP_MATCHER,
    _SUBAGENT_STOP_MATCHER,
    _USER_PROMPT_SUBMIT_MATCHER,
    _advisory_hooks_registered,
    _hook_command,
    _write_codex_hooks_settings,
)


def test_hook_command_uses_daemon_interpreter() -> None:
    command = _hook_command("openphysics.hooks.pre_call")
    expected_prefix = shlex.quote(sys.executable)
    assert command.startswith(expected_prefix + " ")
    assert "-m openphysics.hooks.pre_call" in command
    assert command.endswith("--harness codex")


def test_matcher_constants_target_mcp_writes_and_disk_writes() -> None:
    """Matchers must be anchored and use alternation per Codex's docs;
    unanchored ``Write`` would substring-match ``comm_write_report`` and
    misfire the on-disk-write hook on MCP writes.
    """
    for tool in (
        "mcp__openphysics__comm_get_brief",
        "mcp__openphysics__comm_write_report",
        "mcp__openphysics__comm_judge_prenode",
        "mcp__openphysics__graph_store_prenode",
    ):
        assert tool in _PRE_TOOL_USE_MATCHER
    assert _PRE_TOOL_USE_MATCHER.startswith("^(")
    assert _PRE_TOOL_USE_MATCHER.endswith(")$")
    assert _POST_TOOL_USE_MATCHER == "^(Write|Edit|NotebookEdit)$"


def test_advisory_matcher_constants() -> None:
    """``main_identity`` is anchored to ``workflow.get_status`` so it never takes
    ``pre_call``'s injection. The liveness hooks use an empty matcher: Codex ignores
    it for ``UserPromptSubmit`` / ``Stop`` (matcher-free events) and treats it as
    match-all for ``SubagentStop`` (events/common.rs), which is what we want — the
    daemon resolves the brief and owns the verdict, so no agent-type scoping.
    """
    assert _MAIN_IDENTITY_MATCHER == "^mcp__openphysics__workflow_get_status$"
    assert _USER_PROMPT_SUBMIT_MATCHER == ""
    assert _STOP_MATCHER == ""
    assert _SUBAGENT_STOP_MATCHER == ""


def test_advisory_hooks_registered_detection(tmp_path: Path) -> None:
    """``advisory_hooks_registered`` is False on a missing/attribution-only config
    and True once the full set is written."""
    assert _advisory_hooks_registered(codex_home=tmp_path) is False

    # Upgrade case: a config carrying only the two attribution hooks is not enough.
    config_path = tmp_path / "config.toml"
    config_path.write_text(
        '[[hooks.PreToolUse]]\n'
        'matcher = "^x$"\n'
        '\n'
        '[[hooks.PreToolUse.hooks]]\n'
        'type = "command"\n'
        'command = "/py -m openphysics.hooks.pre_call --harness codex"\n',
        encoding="utf-8",
    )
    assert _advisory_hooks_registered(codex_home=tmp_path) is False

    _write_codex_hooks_settings(codex_home=tmp_path)
    assert _advisory_hooks_registered(codex_home=tmp_path) is True


def _hook_triples(config: dict) -> list[tuple[str, str, str]]:
    """``(event, matcher, module)`` for every handler in a parsed Codex config.

    Asserts the per-handler schema in passing: ``type = "command"``, the command
    begins with the daemon interpreter and dispatches via ``-m`` with
    ``--harness codex``.
    """
    interp = shlex.quote(sys.executable)
    triples: list[tuple[str, str, str]] = []
    for event, entries in config["hooks"].items():
        assert isinstance(entries, list)
        for entry in entries:
            for handler in entry["hooks"]:
                assert handler["type"] == "command"
                command = handler["command"]
                assert command.startswith(interp + " ")
                assert command.endswith("--harness codex")
                module = command.split("-m ", 1)[1].split(" ", 1)[0]
                triples.append((event, entry.get("matcher", ""), module))
    return triples


def test_write_codex_hooks_settings_registers_all_six_hooks(tmp_path: Path) -> None:
    """A top-level ``[hooks]`` table whose event keys carry ``[[hooks.<EVENT>]]`` +
    nested ``[[hooks.<EVENT>.hooks]]`` array-of-tables. Two attribution hooks
    (``pre_call`` / ``log_write``) plus four advisory/liveness hooks
    (``main_identity`` / ``turn_start`` / ``turn_end`` / ``subagent_stop``) register
    across five events — ``PreToolUse`` carries both ``pre_call`` and the
    ``workflow.get_status``-scoped ``main_identity``.
    """
    _write_codex_hooks_settings(codex_home=tmp_path)
    config = tomllib.loads((tmp_path / "config.toml").read_text(encoding="utf-8"))
    assert isinstance(config["hooks"], dict)
    assert set(config["hooks"]) == {
        "PreToolUse",
        "PostToolUse",
        "UserPromptSubmit",
        "Stop",
        "SubagentStop",
    }
    assert set(_hook_triples(config)) == {
        ("PreToolUse", _PRE_TOOL_USE_MATCHER, "openphysics.hooks.pre_call"),
        ("PreToolUse", _MAIN_IDENTITY_MATCHER, "openphysics.hooks.main_identity"),
        ("PostToolUse", _POST_TOOL_USE_MATCHER, "openphysics.hooks.log_write"),
        ("UserPromptSubmit", _USER_PROMPT_SUBMIT_MATCHER, "openphysics.hooks.turn_start"),
        ("Stop", _STOP_MATCHER, "openphysics.hooks.turn_end"),
        ("SubagentStop", _SUBAGENT_STOP_MATCHER, "openphysics.hooks.subagent_stop"),
    }


def test_write_codex_hooks_settings_is_idempotent(tmp_path: Path) -> None:
    _, hash_first = _write_codex_hooks_settings(codex_home=tmp_path)
    _, hash_second = _write_codex_hooks_settings(codex_home=tmp_path)
    assert hash_first == hash_second
    config = tomllib.loads(
        (tmp_path / "config.toml").read_text(encoding="utf-8")
    )
    # PreToolUse carries two OpenPhysics entries (pre_call + main_identity); the
    # other four events carry one each. A second pass adds no duplicates.
    assert len(config["hooks"]["PreToolUse"]) == 2
    assert len(config["hooks"]["PostToolUse"]) == 1
    assert len(config["hooks"]["UserPromptSubmit"]) == 1
    assert len(config["hooks"]["Stop"]) == 1
    assert len(config["hooks"]["SubagentStop"]) == 1


def test_write_codex_hooks_settings_preserves_user_hooks(tmp_path: Path) -> None:
    """Foreign ``[[hooks.<EVENT>]]`` matcher groups survive a regeneration."""
    config_path = tmp_path / "config.toml"
    config_path.write_text(
        '[[hooks.PreToolUse]]\n'
        'matcher = "^MyCustomTool$"\n'
        '\n'
        '[[hooks.PreToolUse.hooks]]\n'
        'type = "command"\n'
        'command = "/usr/bin/my-audit-tool"\n',
        encoding="utf-8",
    )
    _write_codex_hooks_settings(codex_home=tmp_path)
    config = tomllib.loads(config_path.read_text(encoding="utf-8"))
    pre = config["hooks"]["PreToolUse"]
    # Three entries now: the user's custom audit tool + pre_call + main_identity.
    assert len(pre) == 3
    commands = [entry["hooks"][0]["command"] for entry in pre]
    assert "/usr/bin/my-audit-tool" in commands
    assert any(
        "-m openphysics.hooks.pre_call" in command for command in commands
    )
    assert any(
        "-m openphysics.hooks.main_identity" in command for command in commands
    )


def test_write_codex_hooks_settings_replaces_stale_entries(tmp_path: Path) -> None:
    """An existing OpenPhysics hook entry with a stale interpreter path
    is replaced in place, not preserved alongside the new entry.
    """
    config_path = tmp_path / "config.toml"
    config_path.write_text(
        '[[hooks.PreToolUse]]\n'
        'matcher = "^old$"\n'
        '\n'
        '[[hooks.PreToolUse.hooks]]\n'
        'type = "command"\n'
        'command = "/old/python -m openphysics.hooks.pre_call --harness codex"\n',
        encoding="utf-8",
    )
    _write_codex_hooks_settings(codex_home=tmp_path)
    config = tomllib.loads(config_path.read_text(encoding="utf-8"))
    pre_call_entries = [
        entry
        for entry in config["hooks"]["PreToolUse"]
        if any(
            "-m openphysics.hooks.pre_call" in handler["command"]
            for handler in entry["hooks"]
        )
    ]
    assert len(pre_call_entries) == 1
    assert pre_call_entries[0]["hooks"][0]["command"].startswith(
        shlex.quote(sys.executable) + " "
    )


_USER_HANDLER = (
    '[[hooks.PreToolUse.hooks]]\n'
    'type = "command"\n'
    'command = "/usr/bin/my-audit-tool"\n'
)
_OURS_STALE_HANDLER = (
    '[[hooks.PreToolUse.hooks]]\n'
    'type = "command"\n'
    'command = "/old/python -m openphysics.hooks.pre_call --harness codex"\n'
)


@pytest.mark.parametrize("user_first", [True, False])
def test_codex_colocated_user_handler_is_preserved_not_duplicated(
    tmp_path: Path, user_first: bool
) -> None:
    """A user handler co-located inside OpenPhysics's own PreToolUse matcher
    group (a mixed-ownership group) is kept, and our pre_call handler appears
    exactly once — for both handler orderings. Group-level ownership left the mixed
    group verbatim then appended ours (duplicate); handler-level stripping fixes it.
    """
    config_path = tmp_path / "config.toml"
    matcher_line = f"matcher = {json.dumps(_PRE_TOOL_USE_MATCHER)}\n"
    handlers = (
        _USER_HANDLER + "\n" + _OURS_STALE_HANDLER
        if user_first
        else _OURS_STALE_HANDLER + "\n" + _USER_HANDLER
    )
    config_path.write_text(
        "[[hooks.PreToolUse]]\n" + matcher_line + "\n" + handlers,
        encoding="utf-8",
    )

    _write_codex_hooks_settings(codex_home=tmp_path)

    config = tomllib.loads(config_path.read_text(encoding="utf-8"))
    commands = [
        handler["command"]
        for entry in config["hooks"]["PreToolUse"]
        for handler in entry["hooks"]
    ]
    assert "/usr/bin/my-audit-tool" in commands, "co-located user handler must survive"
    pre_call = [c for c in commands if "-m openphysics.hooks.pre_call" in c]
    assert len(pre_call) == 1, "our pre_call handler must be registered exactly once"


def test_write_codex_hooks_settings_preserves_unrelated_tables(
    tmp_path: Path,
) -> None:
    """The MCP-routing table and other non-hook tables must survive."""
    config_path = tmp_path / "config.toml"
    config_path.write_text(
        '[mcp_servers.openphysics]\n'
        'command = "/usr/bin/python"\n'
        'args = ["-m", "openphysics.mcp.server", "--project-root", "/p"]\n',
        encoding="utf-8",
    )
    _write_codex_hooks_settings(codex_home=tmp_path)
    config = tomllib.loads(config_path.read_text(encoding="utf-8"))
    assert config["mcp_servers"]["openphysics"]["command"] == "/usr/bin/python"
    assert len(config["hooks"]["PreToolUse"]) == 2
    assert len(config["hooks"]["PostToolUse"]) == 1


def test_write_codex_hooks_settings_preserves_handlerless_user_matcher(
    tmp_path: Path,
) -> None:
    """A foreign matcher group with *no* handler tables (no owned handler to strip)
    survives — the strip drops a group only when it actually held an OpenPhysics
    handler, never a handler-less user matcher."""
    config_path = tmp_path / "config.toml"
    config_path.write_text(
        '[[hooks.PreToolUse]]\n'
        'matcher = "^MyCustomTool$"\n',
        encoding="utf-8",
    )
    _write_codex_hooks_settings(codex_home=tmp_path)
    text = config_path.read_text(encoding="utf-8")
    assert "^MyCustomTool$" in text, "handler-less user matcher must survive"
    config = tomllib.loads(text)
    pre = config["hooks"]["PreToolUse"]
    assert any(e.get("matcher") == "^MyCustomTool$" for e in pre)
    assert any(
        any("-m openphysics.hooks.pre_call" in h["command"] for h in e.get("hooks", []))
        for e in pre
    )


# ── Live-path coverage (regression for the parallel write_report collision) ──
#
# The collision bug was that the LIVE provider path never registered hooks — the
# writer lived only in the adapters wrapper. These assert the provider's live
# render + setup + readiness now register / verify the pre_call hook on Codex,
# the same way the Claude Code provider does.

from openphysics.providers.codex import CodexAdapter
from openphysics.providers.codex_paths import project_codex_config_path


def test_codex_setup_action_registers_pre_call_hook(tmp_path: Path) -> None:
    proj = tmp_path / "proj"
    adapter = CodexAdapter(codex_home=tmp_path)
    adapter.run_setup_action("fix_mcp_routing", proj)

    # Attribution hooks live in the user-global config.toml.
    config = tomllib.loads((tmp_path / "config.toml").read_text(encoding="utf-8"))
    pre_cmds = [
        h["command"] for entry in config["hooks"]["PreToolUse"] for h in entry["hooks"]
    ]
    assert any("-m openphysics.hooks.pre_call" in c for c in pre_cmds)
    # Per-project MCP routing lives in <project>/.codex/config.toml, not the
    # global config — the two surfaces no longer share a file.
    project_config = tomllib.loads(
        project_codex_config_path(proj).read_text(encoding="utf-8")
    )
    assert "openphysics" in project_config["mcp_servers"]


def test_codex_readiness_flags_missing_then_present_hook(tmp_path: Path) -> None:
    adapter = CodexAdapter(codex_home=tmp_path)
    before = adapter.readiness_checks(tmp_path / "proj")
    hooks_check = next(c for c in before if c.id == "hooks_registration")
    assert hooks_check.status == "blocking"
    assert hooks_check.severity == "error"

    adapter.run_setup_action("fix_mcp_routing", tmp_path / "proj")
    after = adapter.readiness_checks(tmp_path / "proj")
    assert next(c for c in after if c.id == "hooks_registration").status == "ready"


def test_codex_advisory_hooks_readiness_warns_then_ready(tmp_path: Path) -> None:
    """The advisory/liveness row warns (never blocks) when missing, then turns
    ready once 'Fix MCP Routing' registers the four hooks — a separate surface from
    the load-bearing attribution row."""
    adapter = CodexAdapter(codex_home=tmp_path)
    before = adapter.readiness_checks(tmp_path / "proj")
    advisory = next(c for c in before if c.id == "advisory_hooks")
    assert advisory.status == "warning"

    adapter.run_setup_action("fix_mcp_routing", tmp_path / "proj")
    after = adapter.readiness_checks(tmp_path / "proj")
    assert next(c for c in after if c.id == "advisory_hooks").status == "ready"
