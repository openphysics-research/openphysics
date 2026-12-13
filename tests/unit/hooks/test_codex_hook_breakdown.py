"""The per-handler tally behind the Codex hook-approval verdict.

``hooks_trust_state`` answers "may Codex run our hooks"; a surface that has to
walk the user through approving them needs how far along they are, which the
verdict alone cannot say — "3 of 6 approved" and "0 of 6" are the same
``untrusted``. ``hooks_trust_breakdown`` shares that verdict's single walk and
returns the counts underneath it.

Handler totals here are derived from what the writer actually emits, never
hardcoded, so adding a hook does not silently invalidate the arithmetic.
Nothing here reads the real ``~/.codex``.
"""

from __future__ import annotations

import tomllib
from pathlib import Path

import pytest

from openphysics.providers.codex_toml import CodexTomlRefused
from openphysics.providers.codex_hooks_settings import (
    _handler_trust_hash,
    hooks_trust_breakdown,
    write_codex_hooks_settings,
)


_STATE_LABELS = {
    "PreToolUse": "pre_tool_use",
    "PostToolUse": "post_tool_use",
    "UserPromptSubmit": "user_prompt_submit",
    "Stop": "stop",
    "SubagentStop": "subagent_stop",
}


def _our_handlers(config_path: Path) -> list[tuple[str, int, int, dict, dict]]:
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


def _approve(
    config_path: Path, *, skip: str | None = None, corrupt: str | None = None
) -> None:
    """Append the ``[hooks.state]`` record Codex writes on approval.

    ``skip`` names a hook module left out of the record — the user approved
    every handler but that one. ``corrupt`` names one recorded with a stale
    hash instead — approved, then edited. Both are scoped to the module rather
    than the event because two of our handlers share ``PreToolUse``.
    """
    lines = ["", "[hooks.state]"]
    for event, entry_index, handler_index, entry, handler in _our_handlers(config_path):
        if skip is not None and skip in handler["command"]:
            continue
        key = f"{config_path}:{_STATE_LABELS[event]}:{entry_index}:{handler_index}"
        digest = _handler_trust_hash(
            event=event, matcher=entry.get("matcher"), handler=handler
        )
        if corrupt is not None and corrupt in handler["command"]:
            digest = "sha256:" + "0" * 64
        lines.append(f'[hooks.state."{key}"]')
        lines.append(f'trusted_hash = "{digest}"')
    config_path.write_text(
        config_path.read_text(encoding="utf-8") + "\n".join(lines) + "\n",
        encoding="utf-8",
    )


def test_every_handler_approved_counts_the_whole_set(tmp_path: Path) -> None:
    home = tmp_path / "codex_home"
    config_path, _ = write_codex_hooks_settings(codex_home=home)
    expected_total = len(_our_handlers(config_path))
    assert expected_total > 1, "precondition: the writer emits a hook set"
    _approve(config_path)

    breakdown = hooks_trust_breakdown(codex_home=home)
    assert breakdown == {
        "registered": True,
        "approved": expected_total,
        "total": expected_total,
        "verdict": "trusted",
    }


def test_one_unapproved_handler_leaves_the_rest_counted(tmp_path: Path) -> None:
    """The count is the whole point: the verdict says untrusted either way, and
    only ``approved`` distinguishes one missing approval from none at all."""
    home = tmp_path / "codex_home"
    config_path, _ = write_codex_hooks_settings(codex_home=home)
    total = len(_our_handlers(config_path))
    _approve(config_path, skip="pre_call")

    breakdown = hooks_trust_breakdown(codex_home=home)
    assert breakdown["approved"] == total - 1
    assert breakdown["total"] == total
    assert breakdown["registered"] is True
    assert breakdown["verdict"] == "untrusted"


def test_a_stale_hash_is_not_an_approval(tmp_path: Path) -> None:
    """A handler rewritten after approval carries a hash Codex will re-prompt
    for, so it counts against ``approved`` rather than toward it."""
    home = tmp_path / "codex_home"
    config_path, _ = write_codex_hooks_settings(codex_home=home)
    total = len(_our_handlers(config_path))
    _approve(config_path, corrupt="log_write")

    breakdown = hooks_trust_breakdown(codex_home=home)
    assert breakdown["approved"] == total - 1
    assert breakdown["total"] == total
    assert breakdown["verdict"] == "untrusted"


def test_registered_but_never_approved_still_reads_registered(tmp_path: Path) -> None:
    """Codex writes ``[hooks.state]`` only once something is approved, so the
    freshly-registered config has no state table at all. Registration must still
    read true — this is the state the approval flow exists to move the user out
    of, and a false here would send them back to registering forever."""
    home = tmp_path / "codex_home"
    config_path, _ = write_codex_hooks_settings(codex_home=home)

    breakdown = hooks_trust_breakdown(codex_home=home)
    assert breakdown["registered"] is True
    assert breakdown["approved"] == 0
    assert breakdown["total"] == len(_our_handlers(config_path))
    assert breakdown["verdict"] == "unknown"


def test_unregistered_config_counts_nothing(tmp_path: Path) -> None:
    """A config carrying only foreign hooks: none of ours to count."""
    home = tmp_path / "codex_home"
    home.mkdir(parents=True)
    (home / "config.toml").write_text(
        '[[hooks.PreToolUse]]\nmatcher = "^Bash$"\n\n'
        '[[hooks.PreToolUse.hooks]]\ntype = "command"\ncommand = "/bin/true"\n',
        encoding="utf-8",
    )

    assert hooks_trust_breakdown(codex_home=home) == {
        "registered": False,
        "approved": 0,
        "total": 0,
        "verdict": "unknown",
    }


def test_missing_codex_home_reads_unregistered(tmp_path: Path) -> None:
    assert hooks_trust_breakdown(codex_home=tmp_path / "absent") == {
        "registered": False,
        "approved": 0,
        "total": 0,
        "verdict": "unknown",
    }


def test_malformed_config_reads_unregistered(tmp_path: Path) -> None:
    home = tmp_path / "codex_home"
    home.mkdir(parents=True)
    (home / "config.toml").write_text("[hooks\nnot toml", encoding="utf-8")

    assert hooks_trust_breakdown(codex_home=home) == {
        "registered": False,
        "approved": 0,
        "total": 0,
        "verdict": "unknown",
    }


@pytest.mark.parametrize(
    "approval",
    [
        pytest.param(None, id="never_approved"),
        pytest.param({}, id="fully_approved"),
        pytest.param({"skip": "pre_call"}, id="one_missing"),
        pytest.param({"corrupt": "turn_end"}, id="one_stale"),
    ],
)
def test_verdict_matches_the_state_reader(
    tmp_path: Path, approval: dict[str, str] | None
) -> None:
    """One walk, two views: the breakdown's verdict is the value
    ``hooks_trust_state`` returns, so a surface showing the tally beside the
    verdict cannot show the two disagreeing."""
    from openphysics.providers.codex_hooks_settings import hooks_trust_state

    home = tmp_path / "codex_home"
    config_path, _ = write_codex_hooks_settings(codex_home=home)
    if approval is not None:
        _approve(config_path, **approval)

    assert (
        hooks_trust_breakdown(codex_home=home)["verdict"]
        == hooks_trust_state(codex_home=home)
    )


# --- registration from an untouched machine --------------------------------


def test_writer_creates_a_missing_codex_home_and_config(tmp_path: Path) -> None:
    """Registration must work for a user who has never launched Codex: neither
    ``~/.codex/`` nor ``config.toml`` exists yet, and the wizard's Register step
    has to be able to create both."""
    home = tmp_path / "never_launched"
    assert not home.exists()

    config_path, digest = write_codex_hooks_settings(codex_home=home)

    assert home.is_dir()
    assert config_path.is_file()
    assert config_path.parent == home
    assert digest
    # A config Codex can parse, carrying our hooks and nothing else.
    config = tomllib.loads(config_path.read_text(encoding="utf-8"))
    assert config["hooks"]
    assert len(_our_handlers(config_path)) == len(
        [h for entries in config["hooks"].values() for e in entries for h in e["hooks"]]
    )
    assert hooks_trust_breakdown(codex_home=home)["registered"] is True


def test_writer_refuses_rather_than_corrupting_an_unmergeable_config(
    tmp_path: Path,
) -> None:
    """The other half of the same promise: where the writer cannot merge, it
    leaves the user's global config exactly as it found it."""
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

    assert config_path.read_text(encoding="utf-8") == original
