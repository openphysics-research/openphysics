"""Codex hook *approval*, read from Codex's own ``[hooks.state]`` record.

Registration and approval are separate gates: Codex reads a registered hook from
``~/.codex/config.toml`` but skips it at dispatch until the user approves it.
Approval is recorded per handler under
``[hooks.state."<config-path>:<event>:<entry_index>:<handler_index>"]`` as
``trusted_hash`` — the SHA-256 of the handler's normalized identity. Reading it
separates "the user never approved these" from "approved, but not firing", which
registration evidence alone cannot.

The golden vectors below pin the hash construction against real Codex output
(literal commands and matchers, so the tests are self-contained); every other
fixture is synthetic. Nothing here reads the real ``~/.codex``.
"""

from __future__ import annotations

import tomllib
from pathlib import Path

from openphysics.providers.codex_toml import CodexTomlRefused
from openphysics.providers.codex_hooks_settings import (
    _handler_trust_hash,
    hooks_trust_state,
    write_codex_hooks_settings,
)


# --- golden vectors: the serialization Codex actually hashes ---------------

# Codex hashes a normalized identity — event label, matcher group reduced to the
# one handler, ``timeout`` defaulted to 600, ``async`` always present — rendered
# to canonical JSON (keys sorted, no whitespace).
#
# Captured 2026-09-16 from codex-cli 0.153.4 on a throwaway ``CODEX_HOME``, by
# asking Codex for the hashes itself: the app-server ``hooks/list`` RPC reports a
# ``currentHash`` per registered handler. That is the same quantity Codex
# persists as ``trusted_hash`` on approval — verified against six approved
# handlers on this machine, where ``currentHash`` and the recorded
# ``trusted_hash`` are byte-identical — and unlike approval it needs no
# interactive prompt. The interpreter path is the throwaway install the capture
# ran from, so no real home reaches the published tree.
_GOLDEN_PRE_CALL_COMMAND = (
    "/tmp/opcapture/home/researcher/.local/share/openphysics/venv/bin/python "
    "-m openphysics.hooks.pre_call --harness codex"
)
_GOLDEN_PRE_CALL_MATCHER = (
    "^(mcp__openphysics__comm_get_brief|mcp__openphysics__comm_write_report"
    "|mcp__openphysics__comm_judge_prenode"
    "|mcp__openphysics__graph_store_prenode"
    "|mcp__openphysics__graph_store_prenodes_batch"
    "|mcp__openphysics__graph_delete_prenode"
    "|mcp__openphysics__graph_get_my_prenodes"
    "|mcp__openphysics__graph_judge_node|mcp__openphysics__graph_flag_node"
    "|mcp__openphysics__graph_propose_node_edit"
    "|mcp__openphysics__workflow_record_papercut"
    "|mcp__openphysics__workflow_get_status)$"
)
_GOLDEN_PRE_CALL_HASH = (
    "sha256:8ca6bde90dbf41ad67e6a84771f8e9031f477d9313ec7f3b3b61dce53d02b9df"
)

_GOLDEN_TURN_END_COMMAND = (
    "/tmp/opcapture/home/researcher/.local/share/openphysics/venv/bin/python "
    "-m openphysics.hooks.turn_end --harness codex"
)
_GOLDEN_TURN_END_HASH = (
    "sha256:fa08a2f3b6ee4965b783802020cd25cb070a0019c9a4ce9bad758aaa2ee65973"
)


def test_trust_hash_matches_codex_for_a_matcher_bearing_event() -> None:
    assert (
        _handler_trust_hash(
            event="PreToolUse",
            matcher=_GOLDEN_PRE_CALL_MATCHER,
            handler={"type": "command", "command": _GOLDEN_PRE_CALL_COMMAND},
        )
        == _GOLDEN_PRE_CALL_HASH
    )


def test_trust_hash_drops_the_matcher_on_matcher_free_events() -> None:
    """Codex ignores the matcher on ``Stop``/``UserPromptSubmit`` and hashes as
    if none were declared — our writer emits ``matcher = ""`` on both, so a hash
    that kept it would never match."""
    assert (
        _handler_trust_hash(
            event="Stop",
            matcher="",
            handler={"type": "command", "command": _GOLDEN_TURN_END_COMMAND},
        )
        == _GOLDEN_TURN_END_HASH
    )


def test_trust_hash_default_timeout_is_explicit() -> None:
    """An explicit ``timeout = 600`` and an absent one are the same hook."""
    handler = {"type": "command", "command": _GOLDEN_PRE_CALL_COMMAND}
    assert _handler_trust_hash(
        event="PreToolUse", matcher=_GOLDEN_PRE_CALL_MATCHER, handler=handler
    ) == _handler_trust_hash(
        event="PreToolUse",
        matcher=_GOLDEN_PRE_CALL_MATCHER,
        handler={**handler, "timeout": 600},
    )


# --- reader over synthetic configs -----------------------------------------


def _our_handlers(config_path: Path) -> list[tuple[str, int, int, dict]]:
    """Every OpenPhysics handler in a written config, with its coordinates."""
    config = tomllib.loads(config_path.read_text(encoding="utf-8"))
    found = []
    for event, entries in config.get("hooks", {}).items():
        if event == "state" or not isinstance(entries, list):
            continue
        for entry_index, entry in enumerate(entries):
            for handler_index, handler in enumerate(entry.get("hooks") or []):
                if "-m openphysics.hooks." in handler.get("command", ""):
                    found.append((event, entry_index, handler_index, entry, handler))
    return found


_STATE_LABELS = {
    "PreToolUse": "pre_tool_use",
    "PostToolUse": "post_tool_use",
    "UserPromptSubmit": "user_prompt_submit",
    "Stop": "stop",
    "SubagentStop": "subagent_stop",
}


def _approve(config_path: Path, *, corrupt: str | None = None) -> None:
    """Append the ``[hooks.state]`` record Codex would write on approval.

    ``corrupt`` names an event whose recorded hash is written wrong instead,
    standing in for a handler edited after approval.
    """
    lines = ["", "[hooks.state]"]
    for event, entry_index, handler_index, entry, handler in _our_handlers(config_path):
        key = (
            f"{config_path}:{_STATE_LABELS[event]}:{entry_index}:{handler_index}"
        )
        digest = _handler_trust_hash(
            event=event, matcher=entry.get("matcher"), handler=handler
        )
        if corrupt == event:
            digest = "sha256:" + "0" * 64
        lines.append(f'[hooks.state."{key}"]')
        lines.append(f'trusted_hash = "{digest}"')
    config_path.write_text(
        config_path.read_text(encoding="utf-8") + "\n".join(lines) + "\n",
        encoding="utf-8",
    )


def test_trusted_when_every_handler_is_approved(tmp_path: Path) -> None:
    home = tmp_path / "codex_home"
    config_path, _ = write_codex_hooks_settings(codex_home=home)
    _approve(config_path)
    assert hooks_trust_state(codex_home=home) == "trusted"


def test_untrusted_when_the_state_table_omits_our_hooks(tmp_path: Path) -> None:
    """The load-bearing distinction: Codex records approvals here — it wrote one
    for another hook — and holds none for ours."""
    home = tmp_path / "codex_home"
    config_path, _ = write_codex_hooks_settings(codex_home=home)
    config_path.write_text(
        config_path.read_text(encoding="utf-8")
        + '\n[hooks.state]\n[hooks.state."/elsewhere/config.toml:pre_tool_use:0:0"]\n'
        'trusted_hash = "sha256:' + "a" * 64 + '"\n',
        encoding="utf-8",
    )
    assert hooks_trust_state(codex_home=home) == "untrusted"


def test_untrusted_when_a_recorded_hash_no_longer_matches(tmp_path: Path) -> None:
    """A handler rewritten after approval reads untrusted — correct: Codex
    re-prompts for it."""
    home = tmp_path / "codex_home"
    config_path, _ = write_codex_hooks_settings(codex_home=home)
    _approve(config_path, corrupt="PreToolUse")
    assert hooks_trust_state(codex_home=home) == "untrusted"


def test_untrusted_when_only_some_handlers_are_approved(tmp_path: Path) -> None:
    home = tmp_path / "codex_home"
    config_path, _ = write_codex_hooks_settings(codex_home=home)
    text = config_path.read_text(encoding="utf-8")
    event, entry_index, handler_index, entry, handler = _our_handlers(config_path)[0]
    key = f"{config_path}:{_STATE_LABELS[event]}:{entry_index}:{handler_index}"
    digest = _handler_trust_hash(
        event=event, matcher=entry.get("matcher"), handler=handler
    )
    config_path.write_text(
        f'{text}\n[hooks.state]\n[hooks.state."{key}"]\ntrusted_hash = "{digest}"\n',
        encoding="utf-8",
    )
    assert hooks_trust_state(codex_home=home) == "untrusted"


def test_trusted_when_our_hooks_sit_at_a_nonzero_entry_index(tmp_path: Path) -> None:
    """Coordinates are positional, so a user hook ahead of ours shifts every
    index — the reader must locate ours rather than assume entry 0."""
    home = tmp_path / "codex_home"
    home.mkdir(parents=True)
    (home / "config.toml").write_text(
        '[[hooks.PreToolUse]]\nmatcher = "^Bash$"\n\n'
        '[[hooks.PreToolUse.hooks]]\ntype = "command"\ncommand = "/bin/true"\n',
        encoding="utf-8",
    )
    config_path, _ = write_codex_hooks_settings(codex_home=home)

    handlers = _our_handlers(config_path)
    pre_call = next(h for h in handlers if "pre_call" in h[4]["command"])
    assert pre_call[1] != 0, "precondition: the user hook must displace ours"

    _approve(config_path)
    assert hooks_trust_state(codex_home=home) == "trusted"


# --- no-evidence cases (never "untrusted") ---------------------------------


def test_unknown_when_the_config_is_missing(tmp_path: Path) -> None:
    assert hooks_trust_state(codex_home=tmp_path / "absent") == "unknown"


def test_unknown_when_the_config_is_malformed(tmp_path: Path) -> None:
    home = tmp_path / "codex_home"
    home.mkdir(parents=True)
    (home / "config.toml").write_text("[hooks\nnot toml", encoding="utf-8")
    assert hooks_trust_state(codex_home=home) == "unknown"


def test_unknown_when_no_state_table_exists(tmp_path: Path) -> None:
    """Our hooks are registered and no state table exists at all. Codex writes
    that table only when a hook is approved, so an absent table cannot be told
    apart from a Codex that records no approvals — absence of the record is
    absence of evidence, unlike a record that omits our hooks."""
    home = tmp_path / "codex_home"
    write_codex_hooks_settings(codex_home=home)
    assert hooks_trust_state(codex_home=home) == "unknown"


def test_unknown_when_none_of_our_hooks_are_registered(tmp_path: Path) -> None:
    """The registration row owns "our hooks are absent"; trust says nothing."""
    home = tmp_path / "codex_home"
    home.mkdir(parents=True)
    (home / "config.toml").write_text(
        '[[hooks.PreToolUse]]\nmatcher = "^Bash$"\n\n'
        '[[hooks.PreToolUse.hooks]]\ntype = "command"\ncommand = "/bin/true"\n\n'
        '[hooks.state]\n[hooks.state."x:pre_tool_use:0:0"]\n'
        'trusted_hash = "sha256:deadbeef"\n',
        encoding="utf-8",
    )
    assert hooks_trust_state(codex_home=home) == "unknown"


def test_trusted_through_a_symlinked_codex_home(tmp_path: Path) -> None:
    """The state key embeds the path Codex resolved at approval time; reading
    the same config through another spelling must not flip approved hooks to
    a permanent re-approval nag. The suffix carries the identity."""
    home = tmp_path / "codex_home"
    config_path, _ = write_codex_hooks_settings(codex_home=home)
    _approve(config_path)
    link = tmp_path / "linked_home"
    link.symlink_to(home)
    assert hooks_trust_state(codex_home=link) == "trusted"


def test_unknown_when_no_record_matches_ours_at_all(tmp_path: Path) -> None:
    """State entries exist only at coordinates none of our handlers occupy:
    that cannot distinguish never-approved from a path spelling we did not
    reproduce, so it reads unknown — the mismatch arm, not absence, is the
    positive untrusted evidence."""
    home = tmp_path / "codex_home"
    config_path, _ = write_codex_hooks_settings(codex_home=home)
    config_path.write_text(
        config_path.read_text(encoding="utf-8")
        + '\n[hooks.state]\n[hooks.state."/elsewhere/config.toml:session_start:9:9"]\n'
        'trusted_hash = "sha256:' + "b" * 64 + '"\n',
        encoding="utf-8",
    )
    assert hooks_trust_state(codex_home=home) == "unknown"


def test_unknown_when_our_hook_rides_an_unrecognized_event(tmp_path: Path) -> None:
    """A Codex release that renames an event must not read as trusted: an
    unmapped event carrying our marker degrades the verdict to unknown."""
    home = tmp_path / "codex_home"
    config_path, _ = write_codex_hooks_settings(codex_home=home)
    _approve(config_path)
    config_path.write_text(
        config_path.read_text(encoding="utf-8")
        + '\n[[hooks.SessionEnd]]\nmatcher = ""\n'
        '[[hooks.SessionEnd.hooks]]\ntype = "command"\n'
        'command = "python -m openphysics.hooks.turn_end"\n',
        encoding="utf-8",
    )
    assert hooks_trust_state(codex_home=home) == "unknown"


def test_hook_write_refuses_to_corrupt_an_unmergeable_config(tmp_path: Path) -> None:
    """A hook event declared as an inline array, where a hook of ours has to
    be added under it: the writer refuses — with the user's global config
    intact and the edit to make by hand — and never leaves Codex unable to
    parse its own configuration."""
    import pytest

    home = tmp_path / "codex_home"
    home.mkdir(parents=True)
    config_path = home / "config.toml"
    original = '[hooks]\nPreToolUse = [{matcher = "^Bash$", hooks = []}]\n'
    config_path.write_text(original, encoding="utf-8")

    with pytest.raises(CodexTomlRefused) as raised:
        write_codex_hooks_settings(codex_home=home)

    assert raised.value.reason == "hooks_form"
    assert str(raised.value) == (
        f"{config_path} declares hooks.PreToolUse in a form other than "
        "[[hooks.PreToolUse]] tables"
    )
    assert raised.value.hand_edit.startswith(
        "Declare hooks.PreToolUse as [[hooks.PreToolUse]] tables."
    )

    assert config_path.read_text(encoding="utf-8") == original
    tomllib.loads(config_path.read_text(encoding="utf-8"))
