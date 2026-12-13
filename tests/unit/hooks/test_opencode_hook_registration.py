"""OpenPhysics hook registration for OpenCode — the ``plugin`` entry.

OpenCode has no per-event command lines: the whole registration is one entry in
``<root>/.opencode/opencode.json`` naming the shim inside the installed package,
written in OpenCode's ``[spec, options]`` form with the interpreter the shim
spawns the hook modules with.

Mirrors ``test_codex_hook_registration.py``, whose subject is the same seam in
Codex's TOML.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from openphysics.providers.opencode.config import (
    apply_openphysics_keys,
    openphysics_mcp_entry,
    write_opencode_config,
)
from openphysics.providers.opencode.hooks_settings import (
    PYTHON_OPTION,
    packaged_shim_path,
    plugin_options,
    plugin_registered,
    plugin_spec,
)


def _write(root: Path, *, python: str | None = None) -> Path:
    path, _ = write_opencode_config(
        root,
        mcp_entry=openphysics_mcp_entry(command=[sys.executable, "-m", "x"]),
        plugin_target=plugin_spec(python=python),
    )
    return path


def _config(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def test_plugin_spec_is_a_file_url_plus_the_interpreter() -> None:
    """``Path.as_uri`` is the form Node's ``pathToFileURL`` produces, which is what
    OpenCode dedupes local plugin specs on."""
    spec, options = plugin_spec()
    assert spec == packaged_shim_path().as_uri()
    assert spec.startswith("file:///")
    assert options == {PYTHON_OPTION: sys.executable}


def test_plugin_spec_takes_an_explicit_shim_and_interpreter() -> None:
    spec, options = plugin_spec(Path("/opt/op/plugin.ts"), python="/opt/py")
    assert spec == "file:///opt/op/plugin.ts"
    assert options == {PYTHON_OPTION: "/opt/py"}


def test_writing_the_config_registers_the_shim(tmp_path: Path) -> None:
    path = _write(tmp_path)
    assert _config(path)["plugin"] == [plugin_spec()]
    assert plugin_registered(tmp_path) is True


def test_registration_is_idempotent(tmp_path: Path) -> None:
    """The adapter re-asserts the entry on every compose; a second pass must
    leave the file byte-identical."""
    path = _write(tmp_path)
    first = path.read_bytes()
    _write(tmp_path)
    assert path.read_bytes() == first
    assert len(_config(path)["plugin"]) == 1


def test_a_moved_interpreter_replaces_the_entry_rather_than_adding_one(
    tmp_path: Path,
) -> None:
    """OpenCode dedupes plugin specs on the specifier alone, so a second entry
    for the same shim is dead weight the file would carry forever. The writer
    matches on the specifier and replaces in place."""
    path = _write(tmp_path, python="/old/venv/bin/python")
    _write(tmp_path, python="/new/venv/bin/python")
    plugins = _config(path)["plugin"]
    assert plugins == [plugin_spec(python="/new/venv/bin/python")]


def test_a_users_own_plugin_entry_is_preserved_in_place(tmp_path: Path) -> None:
    config_path = tmp_path / ".opencode" / "opencode.json"
    config_path.parent.mkdir(parents=True)
    config_path.write_text(
        json.dumps({"plugin": ["their-plugin", ["other", {"opt": 1}]]}),
        encoding="utf-8",
    )
    _write(tmp_path)
    assert _config(config_path)["plugin"] == [
        "their-plugin",
        ["other", {"opt": 1}],
        plugin_spec(),
    ]


def test_an_entry_written_before_the_options_form_is_replaced(tmp_path: Path) -> None:
    """A project composed by an older OpenPhysics carries the bare-string form.
    It names the same specifier, so the recompose upgrades it in place."""
    config_path = tmp_path / ".opencode" / "opencode.json"
    config_path.parent.mkdir(parents=True)
    config_path.write_text(
        json.dumps({"plugin": [packaged_shim_path().as_uri()]}), encoding="utf-8"
    )
    _write(tmp_path)
    assert _config(config_path)["plugin"] == [plugin_spec()]


def test_a_plugin_key_of_the_wrong_shape_is_refused_not_replaced() -> None:
    with pytest.raises(Exception):
        apply_openphysics_keys(
            {"plugin": 42},
            mcp_entry=openphysics_mcp_entry(command=["py"]),
            plugin_target=plugin_spec(),
        )


def test_a_bare_string_plugin_key_is_absorbed() -> None:
    """OpenCode's schema accepts a bare string here as well as a list."""
    updated = apply_openphysics_keys(
        {"plugin": "their-plugin"},
        mcp_entry=openphysics_mcp_entry(command=["py"]),
        plugin_target=plugin_spec(),
    )
    assert updated["plugin"] == ["their-plugin", plugin_spec()]


def test_unregistered_projects_report_false(tmp_path: Path) -> None:
    assert plugin_registered(tmp_path) is False


def test_a_foreign_plugin_entry_is_not_our_registration(tmp_path: Path) -> None:
    config_path = tmp_path / ".opencode" / "opencode.json"
    config_path.parent.mkdir(parents=True)
    config_path.write_text(
        json.dumps({"plugin": ["file:///elsewhere/plugin.ts"]}), encoding="utf-8"
    )
    assert plugin_registered(tmp_path) is False


def test_an_unparseable_config_reports_unregistered_rather_than_raising(
    tmp_path: Path,
) -> None:
    """Every caller of this reader is a diagnostic; a broken config is a thing to
    report, never a thing to raise from."""
    config_path = tmp_path / ".opencode" / "opencode.json"
    config_path.parent.mkdir(parents=True)
    config_path.write_text("{not json", encoding="utf-8")
    assert plugin_registered(tmp_path) is False


def test_a_registration_in_a_jsonc_config_is_seen(tmp_path: Path) -> None:
    """A hand-added entry in a file carrying comments and trailing commas is a
    registration OpenCode honours, so the diagnostic has to see it too: reading
    the file as plain JSON reports a live hook as absent."""
    config_path = tmp_path / ".opencode" / "opencode.json"
    config_path.parent.mkdir(parents=True)
    spec, options = plugin_spec()
    config_path.write_text(
        "{\n"
        "  // added by hand\n"
        f'  "plugin": [[{json.dumps(spec)}, {json.dumps(options)}],],\n'
        "}\n",
        encoding="utf-8",
    )
    assert plugin_registered(tmp_path) is True


def test_plugin_options_default_to_the_running_interpreter() -> None:
    """The process writing the config is by construction the one with
    ``openphysics`` importable."""
    assert plugin_options() == {PYTHON_OPTION: sys.executable}
