"""A configuration file the OpenCode writer refuses: the rows and Configure agree.

The writer's dry run (``config.rewrite_refusal``) says what refuses a file, and
readiness reads it once. An owned key of a shape the writer cannot merge into
gives the configuration row a state of its own, in a file of either kind: the
key, what it holds and what the writer accepts there, with the repair as the
remedy. Any other refusal of a file whose entries are not the intended ones —
a text that does not encode, a file the daemon's account may not write — lists
the edits to make by hand, in a plain file as in a JSONC one. The mismatch row
carries the configuration row's remedy for a file in the other major's form
that the dry run refuses. Configure names the same cause.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from openphysics.providers.opencode import config as v1_config
from openphysics.providers.opencode import hooks_settings as v1_hooks
from openphysics.providers.opencode import probe
from openphysics.providers.opencode import readiness as v1_readiness
from openphysics.providers.opencode.v2 import config as v2_config
from openphysics.providers.opencode.v2 import hooks_settings as v2_hooks
from openphysics.providers.opencode.v2 import readiness as v2_readiness
from openphysics.providers.opencode_paths import project_opencode_config_path


_VERSIONS = {1: (1, 18, 26), 2: (2, 1, 2)}
_BANNERS = {1: "1.18.26", 2: "opencode v2.1.2"}
_READINESS = {1: v1_readiness, 2: v2_readiness}
_CONFIG = {1: v1_config, 2: v2_config}
_HOOKS = {1: v1_hooks, 2: v2_hooks}
_COMMAND = ["python", "-m", "openphysics.mcp.server"]

_POSIX_PERMISSIONS = pytest.mark.skipif(
    os.name != "posix" or (hasattr(os, "geteuid") and os.geteuid() == 0),
    reason="POSIX permissions",
)
_POSIX_SYMLINKS = pytest.mark.skipif(os.name != "posix", reason="POSIX symlinks")


def _project(tmp_path: Path, major: int) -> tuple[Path, Path]:
    probe.reset_version_memo()
    probe.seed_version_memo(None, _VERSIONS[major])
    root = tmp_path / "project"
    home = tmp_path / "home"
    (root / ".openphysics").mkdir(parents=True)
    home.mkdir()
    return root, home


def _write(root: Path, text: str) -> Path:
    path = project_opencode_config_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _text(config: dict, *, jsonc: bool) -> str:
    return ("// mine\n" if jsonc else "") + json.dumps(config, indent=2) + "\n"


def _rows(root: Path, home: Path, major: int, *, executable: Path | None = None) -> dict:
    env = {"HOME": str(home), "PATH": ""}
    if executable is not None:
        env["OPENPHYSICS_OPENCODE_PATH"] = str(executable)
    rows = _READINESS[major].readiness_checks(root, provider_name="opencode", env=env)
    return {row.id: row for row in rows}


def _intended(root: Path, major: int) -> tuple[dict, object]:
    from openphysics.providers.opencode.adapter import OpenCodeAdapter

    mcp_entry = _CONFIG[major].openphysics_mcp_entry(
        command=OpenCodeAdapter._mcp_server_command(root.resolve())
    )
    return mcp_entry, _HOOKS[major].plugin_spec()


def _hand_edit_remedy(root: Path, major: int, config: dict) -> str:
    mcp_entry, plugin_target = _intended(root, major)
    edits = _CONFIG[major].hand_edits(config, mcp_entry=mcp_entry, plugin_target=plugin_target)
    return (
        f"OpenPhysics could not update its own entries in this file. {edits} Then "
        "start a new OpenCode session."
    )


def _repair_remedy(path: Path) -> str:
    return f"Repair {path} (or move it aside), then run 'Configure OpenCode for this project'."


def _configure(root: Path, major: int):
    return _READINESS[major].run_setup_action("configure", root, provider_name="opencode")


def _hand_edit_result(root: Path, major: int, config: dict) -> str:
    """The opening of Configure's result for a file it could not update."""
    mcp_entry, plugin_target = _intended(root, major)
    edits = _CONFIG[major].hand_edits(config, mcp_entry=mcp_entry, plugin_target=plugin_target)
    path = project_opencode_config_path(root)
    return (
        "OpenCode configuration was left untouched: OpenPhysics could not update "
        f"its own entries in {path}, so the OpenPhysics keys were not written. {edits}"
    )


def _created(root: Path) -> set[Path]:
    return {path for path in (root / ".opencode").rglob("*")} if (root / ".opencode").exists() else set()


# --- an owned key of the wrong shape ------------------------------------------------


_SHAPES = {
    1: [
        ({"mcp": []}, "mcp", "a list", "an object"),
        ({"mcp": {"openphysics": "theirs"}}, "mcp.openphysics", "a string", "an object"),
        ({"plugin": 42}, "plugin", "a number", "a list or a string"),
        ({"plugin": True}, "plugin", "a boolean", "a list or a string"),
        ({"instructions": {"file": "notes.md"}}, "instructions", "an object", "a list or a string"),
    ],
    2: [
        ({"mcp": "theirs"}, "mcp", "a string", "an object"),
        ({"mcp": {"servers": []}}, "mcp.servers", "a list", "an object"),
        ({"mcp": {"servers": {"openphysics": 1.5}}}, "mcp.servers.openphysics", "a number", "an object"),
        ({"plugins": {}}, "plugins", "an object", "a list or a string"),
        ({"instructions": 3}, "instructions", "a number", "a list or a string"),
    ],
}


@pytest.mark.parametrize("jsonc", [False, True], ids=["plain", "jsonc"])
@pytest.mark.parametrize(
    ("major", "config", "key", "found", "expected"),
    [(major, *case) for major, cases in _SHAPES.items() for case in cases],
)
def test_an_owned_key_of_the_wrong_shape_is_a_state_of_its_own(
    tmp_path: Path, major: int, config: dict, key: str, found: str, expected: str, jsonc: bool
) -> None:
    root, home = _project(tmp_path, major)
    path = _write(root, _text(config, jsonc=jsonc))

    row = _rows(root, home, major)["opencode_config"]

    assert row.status == "blocking"
    assert row.message == (
        f"{path} holds {key} as {found}, not {expected}, so OpenPhysics cannot "
        "update its own entries there."
    )
    assert row.remedy == _repair_remedy(path)
    assert row.setup_action_id == "opencode.configure"

    before = path.read_bytes()
    result = _configure(root, major)
    assert result.message.startswith(f"OpenCode configuration was left untouched: {row.message}")
    assert result.metadata["event"] == "config_owned_key_shape"
    assert path.read_bytes() == before
    assert _created(root) == {path}


def test_the_shape_refusal_carries_its_key_and_kinds() -> None:
    with pytest.raises(v1_config.OpenCodeOwnedKeyShapeError) as excinfo:
        v1_config.apply_openphysics_keys(
            {"mcp": None, "plugin": {"x": 1}}, mcp_entry={}, plugin_target="spec"
        )
    assert (excinfo.value.key, excinfo.value.found, excinfo.value.expected) == (
        "plugin",
        "an object",
        "a list or a string",
    )
    assert str(excinfo.value) == (
        "plugin holds a dict, not a list or a string; the OpenPhysics keys were not written."
    )
    assert [v1_config.json_kind(value) for value in ({}, [], "", 0, 0.5, False, None)] == [
        "an object",
        "a list",
        "a string",
        "a number",
        "a number",
        "a boolean",
        "null",
    ]


# --- any other refusal: the hand edits, in a file of either kind ----------------


_SURROGATE = {1: '{"plugin": "\\ud800"}\n', 2: '{"plugins": "\\ud800"}\n'}


@pytest.mark.parametrize("major", [1, 2])
def test_a_plain_file_whose_text_does_not_encode_lists_the_hand_edits(
    tmp_path: Path, major: int
) -> None:
    root, home = _project(tmp_path, major)
    path = _write(root, _SURROGATE[major])
    config = v1_config.read_opencode_config(path)

    row = _rows(root, home, major)["opencode_config"]

    assert row.status == "blocking"
    assert row.remedy == _hand_edit_remedy(root, major, config)
    result = _configure(root, major)
    assert result.message.startswith(_hand_edit_result(root, major, config))
    assert result.metadata["event"] == "config_jsonc_manual"
    assert path.read_text(encoding="utf-8") == _SURROGATE[major]


@_POSIX_PERMISSIONS
@pytest.mark.parametrize("major", [1, 2])
def test_a_read_only_plain_file_lists_the_hand_edits(tmp_path: Path, major: int) -> None:
    root, home = _project(tmp_path, major)
    path = _write(root, _text({"theme": "dark"}, jsonc=False))
    before = path.read_bytes()
    path.chmod(0o444)
    try:
        row = _rows(root, home, major)["opencode_config"]
        result = _configure(root, major)
    finally:
        path.chmod(0o644)
    assert row.status == "blocking"
    assert row.remedy == _hand_edit_remedy(root, major, {"theme": "dark"})
    assert result.message.startswith(_hand_edit_result(root, major, {"theme": "dark"}))
    assert result.metadata["event"] == "config_jsonc_manual"
    assert path.read_bytes() == before
    assert _created(root) == {path}


@pytest.mark.parametrize("major", [1, 2])
def test_a_fresh_project_is_one_the_writer_can_configure(tmp_path: Path, major: int) -> None:
    root, home = _project(tmp_path, major)
    row = _rows(root, home, major)["opencode_config"]
    assert row.status == "blocking"
    assert row.remedy == (
        "Run 'Configure OpenCode for this project', or recompose — both write the "
        "owned keys."
    )
    result = _configure(root, major)
    assert result.message.startswith("Wrote the OpenPhysics MCP server and attribution plugin")
    assert project_opencode_config_path(root).is_file()
    assert (root / ".opencode" / "agent").is_dir() and (root / ".opencode" / "skill").is_dir()
    assert _rows(root, home, major)["opencode_config"].status == "ready"


# --- the mismatch row over a file the dry run refuses -------------------------------


def _other_form(major: int) -> dict:
    """The other major's complete form, as that major's writer leaves it."""
    other = 3 - major
    entry = _CONFIG[other].openphysics_mcp_entry(command=_COMMAND)
    if other == 1:
        return {"mcp": {"openphysics": entry}, "plugin": [v1_hooks.plugin_spec()]}
    return {"mcp": {"servers": {"openphysics": entry}}, "plugins": [v2_hooks.plugin_spec()]}


def _binary(tmp_path: Path, monkeypatch, major: int) -> Path:
    binary = tmp_path / "opencode"
    binary.write_text("#!/bin/sh\n", encoding="utf-8")
    monkeypatch.setattr(
        v1_readiness,
        "_run_opencode",
        lambda _exe, args: _BANNERS[major] if tuple(args) == ("--version",) else None,
    )
    return binary


@_POSIX_PERMISSIONS
@pytest.mark.parametrize("jsonc", [False, True], ids=["plain", "jsonc"])
@pytest.mark.parametrize("major", [1, 2])
def test_the_mismatch_row_over_a_file_the_dry_run_refuses_carries_the_hand_edits(
    tmp_path: Path, monkeypatch, major: int, jsonc: bool
) -> None:
    root, home = _project(tmp_path, major)
    binary = _binary(tmp_path, monkeypatch, major)
    config = _other_form(major)
    path = _write(root, _text(config, jsonc=jsonc))
    path.chmod(0o444)
    try:
        rows = _rows(root, home, major, executable=binary)
    finally:
        path.chmod(0o644)
    version = rows["opencode_binary"]
    assert f"configured in the OpenCode {3 - major} form" in version.message
    assert version.remedy == _hand_edit_remedy(root, major, config)
    assert rows["opencode_config"].remedy == version.remedy


@pytest.mark.parametrize("jsonc", [False, True], ids=["plain", "jsonc"])
@pytest.mark.parametrize("major", [1, 2])
def test_the_mismatch_row_over_an_owned_key_of_the_wrong_shape_carries_the_repair(
    tmp_path: Path, monkeypatch, major: int, jsonc: bool
) -> None:
    root, home = _project(tmp_path, major)
    binary = _binary(tmp_path, monkeypatch, major)
    path = _write(root, _text({**_other_form(major), "instructions": 5}, jsonc=jsonc))

    rows = _rows(root, home, major, executable=binary)

    version = rows["opencode_binary"]
    assert f"configured in the OpenCode {3 - major} form" in version.message
    assert version.remedy == _repair_remedy(path)
    assert rows["opencode_config"].message == (
        f"{path} holds instructions as a number, not a list or a string, so "
        "OpenPhysics cannot update its own entries there."
    )


# --- Configure never raises for a file system it may not write ----------------------


@pytest.mark.parametrize("major", [1, 2])
def test_a_plain_file_nested_too_deep_to_render_is_refused_with_the_hand_edits(
    tmp_path: Path, major: int
) -> None:
    root, home = _project(tmp_path, major)
    text = '{"deep": ' + "[" * 1500 + "]" * 1500 + "}\n"
    path = _write(root, text)
    mcp_entry, plugin_target = _intended(root, major)
    config = v1_config.read_opencode_config(path)

    with pytest.raises(v1_config.OpenCodeConfigNeedsManualEditError):
        _CONFIG[major].write_opencode_config(root, mcp_entry=mcp_entry, plugin_target=plugin_target)
    row = _rows(root, home, major)["opencode_config"]
    result = _configure(root, major)

    assert row.remedy == _hand_edit_remedy(root, major, config)
    assert result.message.startswith(_hand_edit_result(root, major, config))
    assert path.read_text(encoding="utf-8") == text
    assert _created(root) == {path}


# --- a file that already holds the intended entries needs no write -----------------


def _configured(tmp_path: Path, major: int) -> tuple[Path, Path, Path]:
    root, home = _project(tmp_path, major)
    assert _configure(root, major).message.startswith("Wrote the OpenPhysics MCP server")
    return root, home, project_opencode_config_path(root)


def _insert(path: Path, member: str) -> None:
    """Add ``member`` as the first member of the file's object."""
    text = path.read_text(encoding="utf-8")
    assert text.startswith("{")
    path.write_text("{" + member + "," + text[1:], encoding="utf-8")


def _assert_ready_and_configured(root: Path, home: Path, major: int, path: Path) -> None:
    before = path.read_bytes()
    row = _rows(root, home, major)["opencode_config"]
    result = _configure(root, major)
    assert row.status == "ready", row.remedy
    # The file already holds the entries, so the configure leaves it and says so.
    assert result.message.startswith(
        f"{path} already holds the OpenPhysics MCP server and attribution plugin, and "
    ), result.message
    assert path not in result.changed_files
    assert path.read_bytes() == before


@_POSIX_PERMISSIONS
@pytest.mark.parametrize("jsonc", [False, True], ids=["plain", "jsonc"])
@pytest.mark.parametrize("major", [1, 2])
def test_a_current_read_only_file_is_ready_and_configured(
    tmp_path: Path, major: int, jsonc: bool
) -> None:
    root, home, path = _configured(tmp_path, major)
    if jsonc:
        path.write_text("// mine\n" + path.read_text(encoding="utf-8"), encoding="utf-8")
    path.chmod(0o444)
    try:
        _assert_ready_and_configured(root, home, major, path)
    finally:
        path.chmod(0o644)


@_POSIX_PERMISSIONS
@pytest.mark.parametrize("jsonc", [False, True], ids=["plain", "jsonc"])
@pytest.mark.parametrize("major", [1, 2])
def test_a_current_file_in_a_directory_that_cannot_be_written_is_ready_and_configured(
    tmp_path: Path, major: int, jsonc: bool
) -> None:
    root, home, path = _configured(tmp_path, major)
    if jsonc:
        path.write_text("// mine\n" + path.read_text(encoding="utf-8"), encoding="utf-8")
    path.parent.chmod(0o555)
    try:
        _assert_ready_and_configured(root, home, major, path)
    finally:
        path.parent.chmod(0o755)


@pytest.mark.parametrize(
    "member",
    ['"deep": ' + "[" * 1500 + "]" * 1500, '"note": "\\ud800"'],
    ids=["nested-too-deep-to-render", "lone-surrogate"],
)
@pytest.mark.parametrize("major", [1, 2])
def test_a_file_brought_to_the_intended_entries_by_hand_is_ready_and_configured(
    tmp_path: Path, major: int, member: str
) -> None:
    """A file the writer could not render or encode, once a person has made
    the listed hand edits, needs no write."""
    root, home, path = _configured(tmp_path, major)
    _insert(path, member)
    _assert_ready_and_configured(root, home, major, path)


#: A boolean of the MCP entry each writer writes, and the number Python
#: compares equal to it.
_BOOLEAN_AS_NUMBER = {1: ('"enabled": true', '"enabled": 1'), 2: ('"codemode": false', '"codemode": 0')}


def _boolean_as_number(tmp_path: Path, major: int) -> tuple[Path, Path, Path]:
    """A configured file whose entry holds a number where the writer writes a
    boolean."""
    root, home, path = _configured(tmp_path, major)
    boolean, number = _BOOLEAN_AS_NUMBER[major]
    text = path.read_text(encoding="utf-8")
    assert text.count(boolean) == 1
    path.write_text(text.replace(boolean, number), encoding="utf-8")
    return root, home, path


@_POSIX_PERMISSIONS
@pytest.mark.parametrize("major", [1, 2])
def test_a_read_only_file_whose_boolean_became_a_number_is_not_current(
    tmp_path: Path, major: int
) -> None:
    """The file reads equal to the intended entries to Python, and is not
    them: the row is not ready, and Configure leaves it as it stands."""
    root, home, path = _boolean_as_number(tmp_path, major)
    config = v1_config.read_opencode_config(path)
    before = path.read_bytes()
    path.chmod(0o444)
    try:
        row = _rows(root, home, major)["opencode_config"]
        result = _configure(root, major)
    finally:
        path.chmod(0o644)
    assert row.status == "warning"
    assert row.remedy == _hand_edit_remedy(root, major, config)
    assert result.message.startswith(_hand_edit_result(root, major, config))
    assert path.read_bytes() == before


@pytest.mark.parametrize("major", [1, 2])
def test_a_writable_file_whose_boolean_became_a_number_is_written(
    tmp_path: Path, major: int
) -> None:
    root, home, path = _boolean_as_number(tmp_path, major)
    result = _configure(root, major)
    assert result.message.startswith(
        f"Wrote the OpenPhysics MCP server and attribution plugin into {path}"
    ), result.message
    boolean, number = _BOOLEAN_AS_NUMBER[major]
    text = path.read_text(encoding="utf-8")
    assert boolean in text and number not in text
    assert _rows(root, home, major)["opencode_config"].status == "ready"


# --- a path that stands in the way of the OpenCode files -----------------------------


def _standing_row(path: Path, problem: str) -> tuple[str, str]:
    return (
        f"{path} {problem}, so OpenPhysics cannot write its OpenCode files there.",
        f"Repair {path} (or move it aside), then run 'Configure OpenCode for this project'.",
    )


def _assert_standing(root: Path, home: Path, major: int, path: Path, problem: str) -> None:
    """The configuration row and Configure name ``path`` and ``problem``, and
    Configure creates nothing."""
    before = _created(root)
    row = _rows(root, home, major)["opencode_config"]
    result = _configure(root, major)
    message, remedy = _standing_row(path, problem)
    assert (row.status, row.message, row.remedy) == ("blocking", message, remedy)
    assert row.setup_action_id == "opencode.configure"
    assert result.message.startswith(f"OpenCode configuration was left untouched: {message}")
    assert result.metadata["event"] == "config_unwritable"
    assert _created(root) == before


@_POSIX_PERMISSIONS
@pytest.mark.parametrize("major", [1, 2])
def test_a_missing_file_in_a_directory_that_cannot_be_written_is_that_directory_s_state(
    tmp_path: Path, major: int
) -> None:
    root, home = _project(tmp_path, major)
    directory = project_opencode_config_path(root).parent
    directory.mkdir()
    directory.chmod(0o555)
    try:
        _assert_standing(root, home, major, directory, "is not writable")
    finally:
        directory.chmod(0o755)


@_POSIX_PERMISSIONS
@pytest.mark.parametrize("major", [1, 2])
def test_a_writable_file_in_a_directory_that_cannot_take_the_agent_directory_is_its_state(
    tmp_path: Path, major: int
) -> None:
    """The file could be rewritten in place, but Configure creates ``agent/``
    and ``skill/`` beside it first; the file stays byte-identical."""
    root, home = _project(tmp_path, major)
    path = _write(root, _text({"theme": "dark"}, jsonc=False))
    before = path.read_bytes()
    path.parent.chmod(0o555)
    try:
        _assert_standing(root, home, major, path.parent, "is not writable")
    finally:
        path.parent.chmod(0o755)
    assert path.read_bytes() == before


@pytest.mark.parametrize("major", [1, 2])
def test_an_opencode_that_is_a_file_is_not_a_directory(tmp_path: Path, major: int) -> None:
    root, home = _project(tmp_path, major)
    (root / ".opencode").write_text("not a directory\n", encoding="utf-8")
    _assert_standing(root, home, major, root / ".opencode", "is not a directory")


@pytest.mark.parametrize("major", [1, 2])
@pytest.mark.parametrize("name", ["agent", "skill"])
def test_an_agent_or_skill_that_is_a_file_is_not_a_directory(
    tmp_path: Path, major: int, name: str
) -> None:
    """Configure creates neither directory when one of them stands in the way."""
    root, home = _project(tmp_path, major)
    _write(root, _text({"theme": "dark"}, jsonc=False))
    blocker = root / ".opencode" / name
    blocker.write_text("a file\n", encoding="utf-8")
    _assert_standing(root, home, major, blocker, "is not a directory")


@_POSIX_PERMISSIONS
@pytest.mark.parametrize("with_file", [False, True], ids=["no-file", "file"])
@pytest.mark.parametrize("mode", [0o000, 0o444, 0o644], ids=["000", "444", "644"])
@pytest.mark.parametrize("major", [1, 2])
def test_an_opencode_that_cannot_be_searched_is_that_directory_s_state(
    tmp_path: Path, major: int, mode: int, with_file: bool
) -> None:
    """The configuration file cannot even be looked for, and the row names
    the directory that keeps it from being read, as Configure does; after the
    repair Configure writes."""
    root, home = _project(tmp_path, major)
    directory = project_opencode_config_path(root).parent
    directory.mkdir()
    if with_file:
        _write(root, _text({"theme": "dark"}, jsonc=False))
    before = _created(root)
    directory.chmod(mode)
    try:
        row = _rows(root, home, major)["opencode_config"]
        result = _configure(root, major)
    finally:
        directory.chmod(0o755)
    message, remedy = _standing_row(directory, "is not writable")
    assert (row.status, row.message, row.remedy) == ("blocking", message, remedy)
    assert row.setup_action_id == "opencode.configure"
    assert result.message.startswith(f"OpenCode configuration was left untouched: {message}")
    assert result.metadata["event"] == "config_unwritable"
    assert _created(root) == before
    assert _configure(root, major).message.startswith("Wrote the OpenPhysics MCP server")
    assert _rows(root, home, major)["opencode_config"].status == "ready"


@_POSIX_PERMISSIONS
@pytest.mark.parametrize("major", [1, 2])
def test_read_only_agent_and_skill_directories_that_exist_stand_in_no_way(
    tmp_path: Path, major: int
) -> None:
    """Configure creates the two directories only where they are missing, so
    existing ones need no write."""
    root, home = _project(tmp_path, major)
    path = _write(root, _text({"theme": "dark"}, jsonc=False))
    directories = [root / ".opencode" / name for name in ("agent", "skill")]
    for directory in directories:
        directory.mkdir()
        directory.chmod(0o555)
    try:
        row = _rows(root, home, major)["opencode_config"]
        result = _configure(root, major)
    finally:
        for directory in directories:
            directory.chmod(0o755)
    assert row.remedy == (
        "Run 'Configure OpenCode for this project', or recompose — both write the "
        "owned keys."
    )
    assert result.message.startswith(
        f"Wrote the OpenPhysics MCP server and attribution plugin into {path}"
    ), result.message
    assert _rows(root, home, major)["opencode_config"].status == "ready"


@_POSIX_SYMLINKS
@pytest.mark.parametrize("major", [1, 2])
def test_a_configuration_path_that_is_a_link_loop_cannot_be_resolved(
    tmp_path: Path, major: int
) -> None:
    root, home = _project(tmp_path, major)
    path = project_opencode_config_path(root)
    path.parent.mkdir()
    path.symlink_to(path)
    _assert_standing(root, home, major, path, "cannot be resolved")


@_POSIX_SYMLINKS
@pytest.mark.parametrize("major", [1, 2])
def test_a_configuration_path_that_links_into_a_missing_directory_cannot_be_resolved(
    tmp_path: Path, major: int
) -> None:
    """The write would follow the link to a directory that is not there;
    Configure creates nothing, the agent and skill directories included."""
    root, home = _project(tmp_path, major)
    path = project_opencode_config_path(root)
    path.parent.mkdir()
    target = tmp_path / "elsewhere" / "opencode.json"
    path.symlink_to(target)
    _assert_standing(root, home, major, path, "cannot be resolved")
    assert not target.parent.exists()


@_POSIX_PERMISSIONS
@_POSIX_SYMLINKS
@pytest.mark.parametrize("chain", [False, True], ids=["link", "chain"])
@pytest.mark.parametrize("major", [1, 2])
def test_a_configuration_path_that_links_into_a_directory_that_cannot_be_written_is_its_state(
    tmp_path: Path, major: int, chain: bool
) -> None:
    """The write would create the missing file the link leads to, by itself
    or through a second link, in a directory it may not write; that
    directory is named, and it stays empty."""
    root, home = _project(tmp_path, major)
    path = project_opencode_config_path(root)
    path.parent.mkdir()
    directory = tmp_path / "read-only"
    directory.mkdir()
    target = directory / "opencode.json"
    if chain:
        middle = tmp_path / "middle.json"
        middle.symlink_to(target)
        path.symlink_to(middle)
    else:
        path.symlink_to(target)
    directory.chmod(0o555)
    try:
        _assert_standing(root, home, major, directory, "is not writable")
    finally:
        directory.chmod(0o755)
    assert list(directory.iterdir()) == []


@_POSIX_SYMLINKS
@pytest.mark.parametrize("major", [1, 2])
def test_a_configuration_path_that_links_through_a_file_names_that_file(
    tmp_path: Path, major: int
) -> None:
    """What stands where the link's target directory should be is a file,
    which is named and left as it is."""
    root, home = _project(tmp_path, major)
    path = project_opencode_config_path(root)
    path.parent.mkdir()
    blocker = tmp_path / "afile"
    blocker.write_text("a file\n", encoding="utf-8")
    path.symlink_to(blocker / "opencode.json")
    _assert_standing(root, home, major, blocker, "is not a directory")
    assert blocker.read_text(encoding="utf-8") == "a file\n"


@_POSIX_SYMLINKS
@pytest.mark.parametrize("major", [1, 2])
def test_a_configuration_path_that_links_to_a_missing_file_is_written_through(
    tmp_path: Path, major: int
) -> None:
    """The link's directory exists, so the write creates the file it names."""
    root, home = _project(tmp_path, major)
    path = project_opencode_config_path(root)
    path.parent.mkdir()
    target = tmp_path / "elsewhere" / "opencode.json"
    target.parent.mkdir()
    path.symlink_to(target)
    assert _rows(root, home, major)["opencode_config"].remedy == (
        "Run 'Configure OpenCode for this project', or recompose — both write the "
        "owned keys."
    )
    result = _configure(root, major)
    assert result.message.startswith(
        f"Wrote the OpenPhysics MCP server and attribution plugin into {path}"
    ), result.message
    assert path.is_symlink() and target.is_file()
    assert _rows(root, home, major)["opencode_config"].status == "ready"


@pytest.mark.parametrize("major", [1, 2])
def test_the_mismatch_row_over_a_path_that_stands_in_the_way_carries_its_repair(
    tmp_path: Path, monkeypatch, major: int
) -> None:
    root, home = _project(tmp_path, major)
    binary = _binary(tmp_path, monkeypatch, major)
    _write(root, _text(_other_form(major), jsonc=False))
    blocker = root / ".opencode" / "skill"
    blocker.write_text("a file\n", encoding="utf-8")

    rows = _rows(root, home, major, executable=binary)

    version = rows["opencode_binary"]
    assert f"configured in the OpenCode {3 - major} form" in version.message
    assert version.remedy == _standing_row(blocker, "is not a directory")[1]


@_POSIX_PERMISSIONS
def test_a_directory_to_create_in_needs_search_as_well_as_write(tmp_path: Path) -> None:
    """The nearest existing ancestor of a directory the action creates must be
    one the account may write and search; write alone is not enough."""
    parent = tmp_path / "parent"
    parent.mkdir()
    config_path = tmp_path / "opencode.json"
    transform = lambda data: {**data, "theme": "dark"}  # noqa: E731
    parent.chmod(0o666)
    try:
        refusal = v1_config.rewrite_refusal(
            config_path, transform=transform, directories=(parent / "agent",)
        )
    finally:
        parent.chmod(0o755)
    assert isinstance(refusal, v1_config.OpenCodePathRefusedError)
    assert (refusal.path, refusal.problem) == (parent, "is not writable")
    assert v1_config.rewrite_refusal(
        config_path, transform=transform, directories=(parent / "agent",)
    ) is None


@pytest.mark.parametrize("major", [1, 2])
def test_a_refused_configure_has_retired_what_the_pass_took_first(
    tmp_path: Path, major: int
) -> None:
    """The dry run is asked after the retire pass: a refusal reports what the
    pass took."""
    root, home = _project(tmp_path, major)
    stale = root / ".claude" / "skills" / "openphysics-git"
    stale.mkdir(parents=True)
    (stale / "SKILL.md").write_text(
        "---\nname: openphysics-git\ndescription: a skill.\n---\n\nbody\n", encoding="utf-8"
    )
    _write(root, _text({"mcp": "theirs"}, jsonc=False))

    result = _configure(root, major)

    assert result.message.startswith("OpenCode configuration was left untouched: ")
    assert result.metadata["event"] == "config_owned_key_shape"
    assert not stale.exists()
    assert any("openphysics-git" in item for item in result.metadata["retired"])


# --- what a configure says it did -----------------------------------------------


@pytest.mark.parametrize("jsonc", [False, True], ids=["plain", "jsonc"])
@pytest.mark.parametrize("major", [1, 2])
def test_a_second_configure_says_the_file_already_holds_its_entries_and_names_no_file(
    tmp_path: Path, major: int, jsonc: bool
) -> None:
    from openphysics.providers.opencode_paths import project_agents_dir, project_skills_dir

    root, _home = _project(tmp_path, major)
    path = project_opencode_config_path(root)
    if jsonc:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('{\n  // mine\n  "theme": "dark",\n}\n', encoding="utf-8")
    first = _configure(root, major)
    assert first.message.startswith(
        f"Wrote the OpenPhysics MCP server and attribution plugin into {path}, and "
        f"prepared {project_agents_dir(root)} and {project_skills_dir(root)}. Compose "
        "to fill them. A running OpenCode session"
    ), first.message
    assert path in first.changed_files
    if jsonc:
        assert "// mine" in path.read_text(encoding="utf-8")
    before = path.read_bytes()

    second = _configure(root, major)

    assert second.message == (
        f"{path} already holds the OpenPhysics MCP server and attribution plugin, and "
        f"{project_agents_dir(root)} and {project_skills_dir(root)} are in place. "
        "Compose to fill them. A running OpenCode session picks a recomposed agent up "
        "at its next turn, so recompose between turns rather than during one."
    )
    assert second.changed_files == []
    assert path.read_bytes() == before


@pytest.mark.parametrize("major", [1, 2])
def test_the_reporting_writer_answers_whether_it_wrote_and_the_writer_its_path_and_hash(
    tmp_path: Path, major: int
) -> None:
    root, _home = _project(tmp_path, major)
    mcp_entry, plugin_target = _intended(root, major)
    config = _CONFIG[major]
    first = config.write_opencode_config_reporting(
        root, mcp_entry=mcp_entry, plugin_target=plugin_target
    )
    second = config.write_opencode_config_reporting(
        root, mcp_entry=mcp_entry, plugin_target=plugin_target
    )
    assert (first[2], second[2]) == (True, False)
    assert first[:2] == second[:2]
    assert config.write_opencode_config(
        root, mcp_entry=mcp_entry, plugin_target=plugin_target
    ) == first[:2]


# --- a write that could not be put back ------------------------------------------


@pytest.mark.skipif(os.name != "posix", reason="hard links are POSIX here")
@pytest.mark.parametrize("major", [1, 2])
def test_a_configuration_that_could_not_be_put_back_is_not_said_to_be_untouched(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, major: int
) -> None:
    """A plain file with a second name is written in place; every write meets
    a full disk after twelve bytes, the put-back's among them, so the file is
    left changed and the configure says so."""
    import errno

    from hostile_files import full_after

    root, _home = _project(tmp_path, major)
    path = _write(root, json.dumps({"theme": "dark", "share": "manual"}) + "\n")
    os.link(path, tmp_path / "other.json")
    before = path.read_bytes()
    full_after(monkeypatch, 12)
    result = _configure(root, major)
    monkeypatch.undo()
    assert path.read_bytes() != before
    assert result.message.startswith(
        f"OpenCode configuration could not be written, and {path} could not be put "
        f"back as it was: {os.strerror(errno.ENOSPC)}"
    ), result.message
    assert "left untouched" not in result.message
    assert path in result.changed_files
