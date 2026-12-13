"""The per-fact registration picture behind OpenCode's firing surface.

Codex's analogue (``test_codex_hook_breakdown.py``) tallies approvals, because
approval is Codex's second gate. OpenCode has no approval gate, so its second
gate is delivery: the entry can name our shim and still never stamp anything,
because the file it names is gone or the interpreter its options record has
moved. ``plugin_registration`` reports those independently, and this pins which
of them ``plugin_registered`` — and therefore the firing verdict — is allowed to
turn on.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from openphysics.providers.opencode.hooks_settings import (
    hook_firing_surface,
    packaged_shim_path,
    plugin_registered,
    plugin_registration,
    plugin_spec,
)


def _write_plugin(root: Path, entries: list) -> None:
    path = root / ".opencode" / "opencode.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"plugin": entries}), encoding="utf-8")


def test_an_absent_config_reports_every_fact_negative(tmp_path: Path) -> None:
    registration = plugin_registration(tmp_path)
    assert registration.entry_present is False
    assert registration.interpreter is None
    assert registration.interpreter_exists is False
    assert registration.usable is False
    # The shim itself is package data and is there regardless of any project.
    assert registration.shim_exists is True


def test_a_current_registration_reports_every_fact_positive(tmp_path: Path) -> None:
    _write_plugin(tmp_path, [plugin_spec()])
    registration = plugin_registration(tmp_path)
    assert registration.entry_present is True
    assert registration.shim_exists is True
    assert registration.interpreter == sys.executable
    assert registration.interpreter_exists is True
    assert registration.interpreter_matches_install is True
    assert registration.usable is True


def test_a_moved_interpreter_is_registered_but_unusable(tmp_path: Path) -> None:
    """The distinguishing case. OpenCode still loads the plugin — the spec and
    the file are both fine — and every hook then no-ops, which is exactly the
    'registered yet silent' state the firing verdict exists to name. So
    ``registered`` stays true and the interpreter facts carry the cause."""
    _write_plugin(tmp_path, [plugin_spec(python="/gone/venv/bin/python")])
    registration = plugin_registration(tmp_path)
    assert registration.entry_present is True
    assert registration.interpreter == "/gone/venv/bin/python"
    assert registration.interpreter_exists is False
    assert registration.interpreter_matches_install is False
    assert registration.usable is False
    assert plugin_registered(tmp_path) is True
    assert hook_firing_surface(tmp_path).registered is True


def test_an_interpreter_from_another_install_is_flagged_without_being_condemned(
    tmp_path: Path,
) -> None:
    """A second OpenPhysics install composed this project. The interpreter
    exists and may well work; only the fact that it is not *this* one is
    reported."""
    _write_plugin(tmp_path, [plugin_spec(python="/usr/bin/env")])
    registration = plugin_registration(tmp_path)
    assert registration.interpreter_exists is True
    assert registration.interpreter_matches_install is False
    assert registration.usable is True


def test_a_bare_string_entry_names_no_interpreter(tmp_path: Path) -> None:
    """The pre-options form: registered, and inert until the next compose."""
    _write_plugin(tmp_path, [packaged_shim_path().as_uri()])
    registration = plugin_registration(tmp_path)
    assert registration.entry_present is True
    assert registration.interpreter is None
    assert registration.usable is False


def test_a_bare_string_plugin_value_is_read_as_a_one_entry_list(tmp_path: Path) -> None:
    path = tmp_path / ".opencode" / "opencode.json"
    path.parent.mkdir(parents=True)
    path.write_text(
        json.dumps({"plugin": packaged_shim_path().as_uri()}), encoding="utf-8"
    )
    assert plugin_registration(tmp_path).entry_present is True


def test_a_foreign_entry_is_not_ours(tmp_path: Path) -> None:
    _write_plugin(tmp_path, [["file:///elsewhere/p.ts", {"python": sys.executable}]])
    assert plugin_registration(tmp_path).entry_present is False


def test_the_trust_arms_collapse(tmp_path: Path) -> None:
    """OpenCode applies no approval gate to a plugin, so there is no second state
    to be in once the entry is registered and the untrusted copy is unused."""
    surface = hook_firing_surface(tmp_path)
    assert surface.trust == "trusted"
    assert surface.untrusted_message == ""
    assert surface.untrusted_remedy == ""
    assert surface.untrusted_title == ""
    assert surface.untrusted_body == ""


def test_the_not_firing_copy_names_the_cause_and_the_fix(tmp_path: Path) -> None:
    surface = hook_firing_surface(tmp_path)
    assert "opencode.json" in surface.not_firing_message
    assert "setup action" in surface.not_firing_remedy
    assert surface.not_firing_title
    assert surface.not_firing_body


def test_the_surface_tracks_registration(tmp_path: Path) -> None:
    assert hook_firing_surface(tmp_path).registered is False
    _write_plugin(tmp_path, [plugin_spec()])
    assert hook_firing_surface(tmp_path).registered is True
