"""Registering the OpenCode 2 plugin: the ``plugins`` entry and the directory.

Registration is the entry naming the plugin directory inside *this* install
plus that directory's ``server.ts`` on disk; the interpreter in the entry's
options is reported separately, so a registered plugin whose interpreter has
gone is the registered-yet-silent state the firing verdict names.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from openphysics.providers.opencode import hooks_settings as v1_hooks
from openphysics.providers.opencode.v2 import hooks_settings as v2_hooks
from openphysics.providers.opencode.v2.adapter import OpenCode2Adapter


pytestmark = pytest.mark.opencode_major(2)


def _write_plugins(project: Path, entries: object) -> None:
    path = project / ".opencode" / "opencode.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"plugins": entries}), encoding="utf-8")


def test_the_entry_and_the_directory_are_the_registration(tmp_path: Path) -> None:
    _write_plugins(tmp_path, [v2_hooks.plugin_spec()])
    registration = v2_hooks.plugin_registration(tmp_path)
    assert registration.entry_present
    assert registration.shim_exists
    assert registration.interpreter == sys.executable
    assert registration.interpreter_matches_install
    assert registration.usable
    assert v2_hooks.plugin_registered(tmp_path)


def test_a_bare_string_entry_registers_without_an_interpreter(tmp_path: Path) -> None:
    _write_plugins(tmp_path, [v2_hooks.packaged_plugin_dir().as_uri()])
    registration = v2_hooks.plugin_registration(tmp_path)
    assert registration.entry_present
    assert registration.interpreter is None
    assert not registration.usable
    assert v2_hooks.plugin_registered(tmp_path)


def test_a_stale_tail_is_not_this_install_s_registration(tmp_path: Path) -> None:
    _write_plugins(tmp_path, ["file:///opt/old/openphysics/hooks/_shim/opencode/v2"])
    assert not v2_hooks.plugin_registration(tmp_path).entry_present
    assert not v2_hooks.plugin_registered(tmp_path)


def test_the_opencode_1_entry_is_not_an_opencode_2_registration(tmp_path: Path) -> None:
    path = tmp_path / ".opencode" / "opencode.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"plugin": [v1_hooks.plugin_spec()]}), encoding="utf-8")
    assert not v2_hooks.plugin_registered(tmp_path)
    assert v1_hooks.plugin_registered(tmp_path)


def test_a_later_removal_of_the_id_unregisters(tmp_path: Path) -> None:
    _write_plugins(tmp_path, [v2_hooks.plugin_spec(), "-openphysics"])
    assert not v2_hooks.plugin_registered(tmp_path)


def test_an_unreadable_config_reports_no_registration(tmp_path: Path) -> None:
    path = tmp_path / ".opencode" / "opencode.json"
    path.parent.mkdir(parents=True)
    path.write_text("{not json", encoding="utf-8")
    registration = v2_hooks.plugin_registration(tmp_path)
    assert not registration.entry_present
    assert registration.shim_exists


def test_the_firing_surface_reads_the_opencode_2_entry(tmp_path: Path) -> None:
    _write_plugins(tmp_path, [v2_hooks.plugin_spec()])
    surface = OpenCode2Adapter().hook_firing_surface(tmp_path)
    assert surface.registered is True
    assert surface.trust == "trusted"
    assert surface.not_firing_message == v1_hooks.hook_firing_surface(tmp_path).not_firing_message

    _write_plugins(tmp_path, [])
    assert OpenCode2Adapter().hook_firing_surface(tmp_path).registered is False
