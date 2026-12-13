"""OpenCode readiness rows, setup actions, and the harness-coexistence sweep.

The Codex sibling (``test_codex_readiness_consolidation.py``) pins that each
harness surface is its own row. OpenCode adds three things that need their own
coverage: a version floor read off a live binary, a config layer whose sibling
``.jsonc`` can override what the adapter wrote, and the coexistence sweep — which
is the only readiness surface that is *silent* when it has nothing to say, that
grades one finding blocking, and that a human can dismiss.

Nothing here spawns a process: the environment handed to every call carries an
empty ``PATH``, so the binary lookup fails closed, and the tests that need a
version or a database path monkeypatch the one guarded runner, whose own guards
are pinned in ``tests/unit/oscompat/test_opencode_probe.py``.
"""

from __future__ import annotations

import json
import os
from dataclasses import replace
from pathlib import Path

import pytest

from openphysics.providers import _retire
from openphysics.providers.opencode import config as opencode_config
from openphysics.providers.opencode import readiness
from openphysics.providers.opencode.readiness import _plugin_entry_present
from openphysics.providers.opencode_paths import (
    DATABASE_FROM_RULE_SILENT,
    project_opencode_config_jsonc_path,
    resolve_opencode_paths,
)
from openphysics.providers.root_guidance import render_managed_guidance


PROVIDER = "opencode"


# --- fixtures ---------------------------------------------------------------


def _env(home: Path, *, executable: Path | None = None) -> dict[str, str]:
    """A hermetic environment: no PATH, so no ``opencode`` is ever found unless
    the test names one explicitly."""
    env = {"HOME": str(home), "PATH": ""}
    if executable is not None:
        env["OPENPHYSICS_OPENCODE_PATH"] = str(executable)
    return env


def _project(tmp_path: Path) -> tuple[Path, Path]:
    """A composed OpenCode workspace and the home directory beside it."""
    root = tmp_path / "project"
    home = tmp_path / "home"
    (root / ".openphysics").mkdir(parents=True)
    home.mkdir()
    (root / ".openphysics" / "generated" / "opencode").mkdir(parents=True)
    (root / ".openphysics" / "generated" / "opencode" / "root_guidance.md").write_text(
        "# guidance\n", encoding="utf-8"
    )
    # The managed block a compose installs in the file OpenCode reads, carrying
    # the staged body.
    (root / "AGENTS.md").write_text(
        render_managed_guidance("", "# guidance"), encoding="utf-8"
    )
    (root / ".opencode" / "agent").mkdir(parents=True)
    (root / ".opencode" / "agent" / "openphysics-main.md").write_text("---\n---\n")
    (root / ".opencode" / "agent" / "openphysics-analyst.md").write_text("---\n---\n")
    _write_skill(root / ".opencode" / "skill" / "openphysics-git")
    _write_config(root)
    return root, home


def _write_config(root: Path, **overrides: object) -> Path:
    config: dict[str, object] = {
        "mcp": {
            opencode_config.MCP_SERVER_KEY: opencode_config.openphysics_mcp_entry(
                command=["python", "-m", "openphysics.mcp.server"]
            )
        },
        "plugin": [_plugin_spec()],
    }
    config.update(overrides)
    path = opencode_config.project_opencode_config_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")
    return path


def _plugin_spec() -> str:
    from openphysics.providers.opencode import hooks_settings

    return hooks_settings.plugin_spec()


def _write_skill(directory: Path, *, name: str | None = None) -> Path:
    """A skill directory in the shape every adapter writes it."""
    directory.mkdir(parents=True, exist_ok=True)
    stem = name if name is not None else directory.name
    (directory / "SKILL.md").write_text(
        f"---\nname: {stem}\ndescription: a skill.\n---\n\nbody\n", encoding="utf-8"
    )
    return directory


def _rows(root: Path, home: Path, **kwargs: object) -> list:
    return readiness.readiness_checks(
        root, provider_name=PROVIDER, env=_env(home, **kwargs)  # type: ignore[arg-type]
    )


def _row(rows: list, row_id: str):
    matches = [row for row in rows if row.id == row_id]
    assert len(matches) == 1, f"{row_id} appears {len(matches)} times in {[r.id for r in rows]}"
    return matches[0]


def _sweep_ids(rows: list) -> list[str]:
    return [row.id for row in rows if row.id.startswith("opencode_coexistence")]


# --- one row per surface ----------------------------------------------------


def test_readiness_exposes_each_surface(tmp_path: Path) -> None:
    """Every OpenCode-native surface readiness can speak for is its own row."""
    root, home = _project(tmp_path)
    ids = {row.id for row in _rows(root, home)}
    for expected in {
        "opencode_binary",
        "opencode_config",
        "opencode_mcp_timeout",
        "opencode_plugin",
        "opencode_agents",
        "opencode_skills",
        "opencode_root_guidance",
        "opencode_database",
    }:
        assert expected in ids, f"missing readiness row: {expected}"


def test_a_composed_clean_workspace_reports_its_surfaces_ready(tmp_path: Path) -> None:
    root, home = _project(tmp_path)
    rows = _rows(root, home)
    for row_id in (
        "opencode_config",
        "opencode_mcp_timeout",
        "opencode_agents",
        "opencode_skills",
        "opencode_root_guidance",
    ):
        assert _row(rows, row_id).status == "ready", _row(rows, row_id).message


def test_an_uncomposed_workspace_points_at_the_configure_action(tmp_path: Path) -> None:
    root = tmp_path / "project"
    home = tmp_path / "home"
    (root / ".openphysics").mkdir(parents=True)
    home.mkdir()
    rows = _rows(root, home)
    config_row = _row(rows, "opencode_config")
    assert config_row.status == "blocking"
    assert config_row.setup_action_id == "opencode.configure"
    assert _row(rows, "opencode_plugin").status == "blocking"
    assert _row(rows, "opencode_agents").status == "warning"
    assert _row(rows, "opencode_skills").status == "warning"


def test_a_roster_with_no_primary_agent_says_the_persona_is_unselectable(
    tmp_path: Path,
) -> None:
    """The subagent-only branch: definitions are rendered, but none is the
    ``mode: primary`` agent, so the composed main persona cannot be selected."""
    root, home = _project(tmp_path)
    (root / ".opencode" / "agent" / "openphysics-main.md").unlink()
    row = _row(_rows(root, home), "opencode_agents")
    assert row.status == "warning"
    assert "no primary agent is" in row.message
    assert "1 OpenPhysics subagent(s)" in row.message


def test_a_retired_skill_directory_the_sweep_could_not_empty_is_named(
    tmp_path: Path,
) -> None:
    """The residue of a stale sweep: an OpenPhysics-named directory holding
    something that is not a ``SKILL.md``. OpenCode loads nothing from it, and
    nothing else in the envelope would mention it."""
    root, home = _project(tmp_path)
    (root / ".opencode" / "skill" / "openphysics-retired" / "notes").mkdir(parents=True)
    row = _row(_rows(root, home), "opencode_skills")
    assert row.status == "warning"
    assert "openphysics-retired" in row.message
    assert "hold no SKILL.md" in row.message


def test_a_user_skill_directory_without_a_skill_md_is_not_ours_to_report(
    tmp_path: Path,
) -> None:
    """The residue row names our own stems only; a user's directory in the same
    tree is their business."""
    root, home = _project(tmp_path)
    (root / ".opencode" / "skill" / "their-notes").mkdir(parents=True)
    assert _row(_rows(root, home), "opencode_skills").status == "ready"


def test_an_unparseable_config_blocks_without_being_rewritten(tmp_path: Path) -> None:
    root, home = _project(tmp_path)
    path = opencode_config.project_opencode_config_path(root)
    path.write_text("{ not json", encoding="utf-8")
    rows = _rows(root, home)
    row = _row(rows, "opencode_config")
    assert row.status == "blocking"
    assert path.read_text(encoding="utf-8") == "{ not json"
    # None of the rows that read that file knows anything once it will not
    # parse, so they stay silent rather than guessing "not registered".
    ids = {check.id for check in rows}
    assert not ids & {
        "opencode_plugin",
        "opencode_mcp_timeout",
        "opencode_config_jsonc",
    }
    # The root-guidance row reads the root file, not the config, so it still
    # has something to say.
    assert "opencode_root_guidance" in ids


# --- the config layer -------------------------------------------------------


def test_a_jsonc_sibling_redefining_an_owned_key_is_reported(tmp_path: Path) -> None:
    """The ``.jsonc`` merges after the ``.json``, so its scalars win and no
    recompose can correct it."""
    root, home = _project(tmp_path)
    jsonc = project_opencode_config_jsonc_path(root)
    jsonc.write_text(
        '{\n  // a comment JSON would refuse\n  "mcp": { "openphysics": { "timeout": 1 } }\n}\n',
        encoding="utf-8",
    )
    row = _row(_rows(root, home), "opencode_config_jsonc")
    assert row.status == "warning"
    assert "mcp" in row.message


def test_a_jsonc_sibling_that_leaves_the_owned_keys_alone_is_ready(tmp_path: Path) -> None:
    root, home = _project(tmp_path)
    project_opencode_config_jsonc_path(root).write_text(
        '{\n  "theme": "opencode"\n}\n', encoding="utf-8"
    )
    assert _row(_rows(root, home), "opencode_config_jsonc").status == "ready"


def test_a_jsonc_sibling_is_read_at_the_top_level_only(tmp_path: Path) -> None:
    """The row asks whether the sibling *defines* an owned key, so the document
    is parsed rather than scanned: an owned name nested inside somebody else's
    object is not a redefinition, and a top-level one written on a single line
    is."""
    root, home = _project(tmp_path)
    jsonc = project_opencode_config_jsonc_path(root)

    jsonc.write_text(
        '{\n  // notes\n  "experimental": { "mcp": { "mine": 1 }, "plugin": [] }\n}\n',
        encoding="utf-8",
    )
    assert _row(_rows(root, home), "opencode_config_jsonc").status == "ready"

    jsonc.write_text('{"theme": "dark", "plugin": ["./mine.ts"]}\n', encoding="utf-8")
    row = _row(_rows(root, home), "opencode_config_jsonc")
    assert row.status == "warning"
    assert "plugin" in row.message


def test_a_jsonc_sibling_that_does_not_parse_still_answers(tmp_path: Path) -> None:
    """A row that warns about an override cannot go quiet because the file it
    is warning about is malformed: the scan takes over, and naming a key the
    file does not actually override is the safe side of that."""
    root, home = _project(tmp_path)
    project_opencode_config_jsonc_path(root).write_text(
        '{ "plugin": [  /* unterminated\n', encoding="utf-8"
    )
    row = _row(_rows(root, home), "opencode_config_jsonc")
    assert row.status == "warning"
    assert "plugin" in row.message


def _intended(root: Path) -> tuple[dict, object]:
    """The entries readiness judges the file against when no adapter passes
    them: the ones the configure action writes."""
    from openphysics.providers.opencode.adapter import OpenCodeAdapter

    return (
        opencode_config.openphysics_mcp_entry(
            command=OpenCodeAdapter._mcp_server_command(root.resolve())
        ),
        _plugin_spec(),
    )


def _hand_edit_remedy(root: Path, config: dict) -> str:
    mcp_entry, plugin_target = _intended(root)
    return readiness._CANNOT_REWRITE_REMEDY.format(
        edits=opencode_config.hand_edits(
            config, mcp_entry=mcp_entry, plugin_target=plugin_target
        )
    )


def _refuse_edits(path: Path) -> dict:
    """Make the file one the editor refuses: a comment, and ``mcp`` written
    twice — a duplicate key on the path every write edits. The parse keeps the
    later ``mcp``, so the configuration is the file's as it was."""
    text = path.read_text(encoding="utf-8")
    assert text.startswith("{")
    path.write_text('// mine\n{\n  "mcp": "shadowed",' + text[1:], encoding="utf-8")
    return opencode_config.read_opencode_config(path)


def test_a_jsonc_config_the_writer_can_edit_reads_as_a_plain_one(
    tmp_path: Path,
) -> None:
    """OpenCode reads a commented ``opencode.json`` and the writer edits one in
    place, so its rows are the rows the same file in plain JSON has."""
    root, home = _project(tmp_path)
    plain = _rows(root, home)
    path = opencode_config.project_opencode_config_path(root)
    path.write_text(
        "// the OpenPhysics keys\n" + path.read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    rows = _rows(root, home)
    assert [(row.id, row.status, row.message, row.remedy) for row in rows] == [
        (row.id, row.status, row.message, row.remedy) for row in plain
    ]
    assert _row(rows, "opencode_config").status == "ready"


def test_a_stale_jsonc_config_the_writer_cannot_rewrite_lists_the_hand_edits(
    tmp_path: Path,
) -> None:
    """The keys are there but not the ones the writer would write, and the
    editor refuses the file: the row warns, and its message and remedy are the
    approved ones, the remedy with the edits."""
    root, home = _project(tmp_path)
    path = opencode_config.project_opencode_config_path(root)
    config = _refuse_edits(path)
    row = _row(_rows(root, home), "opencode_config")
    assert row.status == "warning"
    assert row.message == (
        f"{path} carries the two keys OpenPhysics owns, but its OpenPhysics "
        "entries are out of date. Nothing refreshes those keys — the MCP command "
        "and the attribution plugin — so an upgrade that moves the install leaves "
        "them pointing at where it used to be."
    )
    assert row.remedy == _hand_edit_remedy(root, config)
    edits = opencode_config.hand_edits(
        config, mcp_entry=_intended(root)[0], plugin_target=_intended(root)[1]
    )
    assert edits.startswith("Make these 2 edits by hand")
    assert row.remedy == (
        f"OpenPhysics could not update its own entries in this file. {edits} Then "
        "start a new OpenCode session."
    )
    assert row.setup_action_id == "opencode.configure"
    # The rest of the file's rows still read it: the parse is JSONC-tolerant.
    assert _row(_rows(root, home), "opencode_plugin").status == "ready"


@pytest.mark.skipif(
    os.name != "posix" or (hasattr(os, "geteuid") and os.geteuid() == 0),
    reason="POSIX permissions",
)
def test_a_current_jsonc_config_the_writer_cannot_rewrite_draws_no_remedy(
    tmp_path: Path,
) -> None:
    """A read-only JSONC file is one the writer cannot replace; when its entries
    are already the intended ones there is nothing to edit, so it reads as a
    current file does. A stale one in the same state lists its edits."""
    root, home = _project(tmp_path)
    mcp_entry, plugin_target = _intended(root)
    path = _write_config(
        root,
        mcp={opencode_config.MCP_SERVER_KEY: mcp_entry},
        plugin=[plugin_target],
    )
    path.write_text("// mine\n" + path.read_text(encoding="utf-8"), encoding="utf-8")
    path.chmod(0o444)
    try:
        row = _row(_rows(root, home), "opencode_config")
        assert row.status == "ready"
        assert row.remedy is None
        path.chmod(0o644)
        config = _write_config(root)
        config.write_text("// mine\n" + config.read_text(encoding="utf-8"), encoding="utf-8")
        path.chmod(0o444)
        row = _row(_rows(root, home), "opencode_config")
    finally:
        path.chmod(0o644)
    assert row.status == "warning"
    assert row.remedy == _hand_edit_remedy(root, opencode_config.read_opencode_config(path))


@pytest.mark.skipif(
    os.name != "posix" or (hasattr(os, "geteuid") and os.geteuid() == 0),
    reason="POSIX permissions",
)
def test_a_jsonc_config_in_a_read_only_directory_lists_the_hand_edits_configure_reports(
    tmp_path: Path,
) -> None:
    """The in-place write needs the directory for its temporary file: a
    writable JSONC file in a read-only ``.opencode`` gets the hand-edit rows,
    and Configure, which cannot write it either, reports the same edits."""
    root, home = _project(tmp_path)
    path = opencode_config.project_opencode_config_path(root)
    path.write_text("// mine\n" + path.read_text(encoding="utf-8"), encoding="utf-8")
    before = path.read_bytes()
    config = opencode_config.read_opencode_config(path)
    mcp_entry, plugin_target = _intended(root)
    edits = opencode_config.hand_edits(
        config, mcp_entry=mcp_entry, plugin_target=plugin_target
    )
    path.parent.chmod(0o555)
    try:
        row = _row(_rows(root, home), "opencode_config")
        result = readiness.run_setup_action(
            readiness.CONFIGURE_ACTION_ID, root, provider_name=PROVIDER
        )
    finally:
        path.parent.chmod(0o755)
    assert row.status == "warning"
    assert row.remedy == _hand_edit_remedy(root, config)
    assert result.message.startswith(
        "OpenCode configuration was left untouched: "
        f"OpenPhysics could not update its own entries in {path}, so the "
        f"OpenPhysics keys were not written. {edits}"
    )
    assert result.metadata["event"] == "config_jsonc_manual"
    assert path.read_bytes() == before


@pytest.mark.skipif(
    os.name != "posix" or (hasattr(os, "geteuid") and os.geteuid() == 0),
    reason="POSIX permissions",
)
def test_a_locked_opencode_directory_returns_the_rows(tmp_path: Path) -> None:
    """Even the configuration file's existence check raises in a ``.opencode``
    nobody may search; readiness still answers, the configuration row naming
    the directory that keeps the file from being read."""
    root, home = _project(tmp_path)
    locked = root / ".opencode"
    locked.chmod(0o000)
    try:
        rows = _rows(root, home)
    finally:
        locked.chmod(0o755)
    assert _row(rows, "opencode_binary").status == "warning"
    row = _row(rows, "opencode_config")
    assert row.status == "blocking"
    assert row.message == (
        f"{locked} is not writable, so OpenPhysics cannot write its OpenCode files there."
    )


def test_a_jsonc_primary_config_missing_the_owned_keys_is_configured_as_plain(
    tmp_path: Path,
) -> None:
    root = tmp_path / "project"
    home = tmp_path / "home"
    (root / ".openphysics").mkdir(parents=True)
    home.mkdir()
    path = opencode_config.project_opencode_config_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('{\n  // mine\n  "theme": "dark"\n}\n', encoding="utf-8")
    row = _row(_rows(root, home), "opencode_config")
    assert row.status == "blocking"
    assert row.remedy == (
        "Run 'Configure OpenCode for this project', or recompose — both write the "
        "owned keys."
    )
    path.write_text('{\n  // mine\n  "mcp": {},\n  "mcp": {},\n  "theme": "dark"\n}\n', encoding="utf-8")
    row = _row(_rows(root, home), "opencode_config")
    assert row.status == "blocking"
    assert row.remedy == _hand_edit_remedy(root, {"mcp": {}, "theme": "dark"})


def test_no_jsonc_sibling_means_no_row(tmp_path: Path) -> None:
    root, home = _project(tmp_path)
    assert "opencode_config_jsonc" not in {row.id for row in _rows(root, home)}


def test_a_missing_mcp_timeout_is_a_warning(tmp_path: Path) -> None:
    """OpenCode's 30 s default covers connect and listing only; with no timeout
    key each call runs on the MCP SDK's own default."""
    root, home = _project(tmp_path)
    entry = opencode_config.openphysics_mcp_entry(command=["python"])
    entry.pop("timeout")
    _write_config(root, mcp={opencode_config.MCP_SERVER_KEY: entry})
    row = _row(_rows(root, home), "opencode_mcp_timeout")
    assert row.status == "warning"
    assert row.setup_action_id == "opencode.configure"


# --- the plugin -------------------------------------------------------------


def test_the_plugin_row_reads_the_config_when_the_registration_check_is_silent(
    tmp_path: Path, monkeypatch
) -> None:
    """The registration reader may say no while the file plainly registers the
    shim; the file is authoritative for the entry it owns."""
    from openphysics.providers.opencode import hooks_settings

    root, home = _project(tmp_path)
    monkeypatch.setattr(hooks_settings, "plugin_registered", lambda _root: False)
    row = _row(_rows(root, home), "opencode_plugin")
    assert row.status in {"ready", "blocking"}
    assert "not registered" not in row.message


def test_a_registration_the_config_file_cannot_see_still_counts(
    tmp_path: Path, monkeypatch
) -> None:
    """A parent config layer (or ``opencode debug config``) can register the shim
    where this project's own file does not."""
    from openphysics.providers.opencode import hooks_settings

    root, home = _project(tmp_path)
    _write_config(root, plugin=[])
    monkeypatch.setattr(hooks_settings, "plugin_registered", lambda _root: True)
    assert "No OpenPhysics plugin entry" not in _row(_rows(root, home), "opencode_plugin").message


def test_a_missing_shim_blocks_and_names_the_install(tmp_path: Path, monkeypatch) -> None:
    from openphysics.providers.opencode import hooks_settings

    root, home = _project(tmp_path)
    missing = tmp_path / "nowhere" / "plugin.ts"
    monkeypatch.setattr(hooks_settings, "packaged_shim_path", lambda: missing)
    _write_config(root, plugin=[missing.as_uri()])
    row = _row(_rows(root, home), "opencode_plugin")
    assert row.status == "blocking"
    assert str(missing) in row.message
    assert row.remedy and "OpenPhysics" in row.remedy


def test_a_plugin_entry_from_a_previous_install_is_named_as_stale(
    tmp_path: Path, monkeypatch
) -> None:
    """An absolute ``file://`` entry follows the install directory, so an
    OpenPhysics that moved leaves an entry pointing at where it used to be."""
    from openphysics.providers.opencode import hooks_settings

    root, home = _project(tmp_path)
    stale = "file:///old/install/openphysics/" + "/".join(
        hooks_settings.SHIM_RELATIVE_PARTS
    )
    _write_config(root, plugin=[stale])
    monkeypatch.setattr(hooks_settings, "plugin_registered", lambda _root: False)
    row = _row(_rows(root, home), "opencode_plugin")
    assert row.status == "blocking"
    assert stale in row.message
    assert "not this installation's shim" in row.message


def test_an_unregistered_plugin_blocks_and_names_the_collision_consequence(
    tmp_path: Path, monkeypatch
) -> None:
    from openphysics.providers.opencode import hooks_settings

    root, home = _project(tmp_path)
    _write_config(root, plugin=[])
    monkeypatch.setattr(hooks_settings, "plugin_registered", lambda _root: False)
    row = _row(_rows(root, home), "opencode_plugin")
    assert row.status == "blocking"
    assert row.setup_action_id == "opencode.configure"
    assert "parallel" in row.message


def test_a_plugin_entry_with_a_dead_interpreter_blocks(tmp_path: Path) -> None:
    """The entry loads the shim and the shim then spawns nothing: the
    registered-yet-silent state the contract says this row names. The entry
    and the interpreter are written from one install, so this is the narrow
    case of the interpreter path going while the package path stays."""
    from openphysics.providers.opencode import hooks_settings

    root, home = _project(tmp_path)
    gone = tmp_path / "gone" / "bin" / "python"
    _write_config(root, plugin=[hooks_settings.plugin_spec(python=str(gone))])
    row = _row(_rows(root, home), "opencode_plugin")
    assert row.status == "blocking"
    assert str(gone) in row.message and "does not exist" in row.message
    assert row.setup_action_id == "opencode.configure"


def test_a_bare_string_plugin_entry_blocks_for_want_of_an_interpreter(
    tmp_path: Path,
) -> None:
    """The form OpenCode's own docs show carries no options, so the shim has no
    interpreter to spawn and registers no hook."""
    from openphysics.providers.opencode import hooks_settings

    root, home = _project(tmp_path)
    _write_config(root, plugin=[hooks_settings.packaged_shim_path().as_uri()])
    row = _row(_rows(root, home), "opencode_plugin")
    assert row.status == "blocking"
    assert "no interpreter" in row.message


def test_the_hook_python_override_stands_in_for_a_dead_interpreter(
    tmp_path: Path,
) -> None:
    """A test harness may point the shim at an interpreter through
    OPENPHYSICS_HOOK_PYTHON, which the shim prefers over the recorded option."""
    from openphysics.providers.opencode import hooks_settings

    root, home = _project(tmp_path)
    override = tmp_path / "override-python"
    override.write_text("", encoding="utf-8")
    _write_config(root, plugin=[hooks_settings.plugin_spec(python=str(tmp_path / "gone"))])
    rows = readiness.readiness_checks(
        root,
        provider_name=PROVIDER,
        env={**_env(home), "OPENPHYSICS_HOOK_PYTHON": str(override)},
    )
    assert _row(rows, "opencode_plugin").status == "ready"


def test_an_interpreter_on_path_is_an_interpreter(tmp_path: Path) -> None:
    """The shim hands the value to Node's `spawn`, which resolves a bare
    command name through PATH. A hand-written `python3` is a working
    interpreter wherever one is on PATH — in the entry's options and in the
    OPENPHYSICS_HOOK_PYTHON override alike, which is one rule, not two."""
    import shutil

    from openphysics.providers.opencode import hooks_settings

    on_path = shutil.which("python3")
    assert on_path, "this test needs a python3 on PATH"

    root, home = _project(tmp_path)
    _write_config(root, plugin=[hooks_settings.plugin_spec(python="python3")])
    assert _row(_rows(root, home), "opencode_plugin").status == "ready"

    _write_config(root, plugin=[hooks_settings.packaged_shim_path().as_uri()])
    rows = readiness.readiness_checks(
        root,
        provider_name=PROVIDER,
        env={**_env(home), "OPENPHYSICS_HOOK_PYTHON": "python3"},
    )
    assert _row(rows, "opencode_plugin").status == "ready"


# --- the binary and its version --------------------------------------------


@pytest.mark.parametrize(
    ("banner", "expected"),
    [
        ("1.18.26", (1, 18, 26)),
        ("1.18.25", (1, 18, 25)),
        ("2.0.0-beta", (2, 0, 0)),
        ("v1.2.3", (1, 2, 3)),
        ("opencode v2.1.2", (2, 1, 2)),
        ("0.9.0", (0, 9, 0)),
        ("0.0.0-main-202601010000", None),
        ("opencode version 1.18.26", None),
        ("garbage", None),
        ("1.18", None),
        ("", None),
    ],
)
def test_version_parsing(banner: str, expected: tuple[int, int, int] | None) -> None:
    assert readiness.parse_opencode_version(banner) == expected


@pytest.mark.parametrize(
    ("banner", "status"),
    [
        ("1.18.26", "ready"),
        ("1.18.25", "warning"),
        ("2.0.0-beta", "ready"),
        ("not-a-version", "unknown"),
        ("0.9.0", "warning"),
        ("0.0.0-main-202601010000", "unknown"),
    ],
)
def test_the_version_floor_grades_the_binary(
    tmp_path: Path, monkeypatch, banner: str, status: str
) -> None:
    root, home = _project(tmp_path)
    binary = tmp_path / "opencode"
    binary.write_text("#!/bin/sh\n")
    monkeypatch.setattr(
        readiness,
        "_run_opencode",
        lambda _exe, args: banner if tuple(args) == ("--version",) else None,
    )
    row = _row(_rows(root, home, executable=binary), "opencode_binary")
    assert row.status == status
    assert str(readiness.MINIMUM_OPENCODE_VERSION[0]) in row.message


def test_a_missing_binary_warns_without_claiming_a_version(tmp_path: Path) -> None:
    root, home = _project(tmp_path)
    row = _row(_rows(root, home), "opencode_binary")
    assert row.status == "warning"
    assert row.remedy and "OPENPHYSICS_OPENCODE_PATH" in row.remedy


# --- the session database ---------------------------------------------------


def test_a_channel_mismatch_warns_with_both_paths(tmp_path: Path, monkeypatch) -> None:
    """An install off the release channels opens ``opencode-<channel>.db`` while
    the default resolution names ``opencode.db``; transcript observation would
    read a file OpenCode never writes."""
    root, home = _project(tmp_path)
    binary = tmp_path / "opencode"
    binary.write_text("#!/bin/sh\n")
    reported = home / ".local" / "share" / "opencode" / "opencode-local.db"
    monkeypatch.setattr(
        readiness,
        "_run_opencode",
        lambda _exe, args: "1.18.26" if tuple(args) == ("--version",) else str(reported),
    )
    row = _row(_rows(root, home, executable=binary), "opencode_database")
    assert row.status == "warning"
    assert "opencode-local.db" in row.message
    assert "opencode.db" in row.message


@pytest.mark.parametrize("probed", [False, True], ids=["rule", "probed-earlier"])
def test_with_no_binary_the_database_row_names_the_install_remedy(
    tmp_path: Path, probed: bool
) -> None:
    """Both no-binary answers of the database row carry the no-binary row's
    remedy, word for word."""
    root, home = _project(tmp_path)
    database = home / ".local" / "share" / "opencode" / "opencode.db"
    paths = resolve_opencode_paths(
        env=_env(home), database=str(database) if probed else None
    )
    row = _row(
        readiness.readiness_checks(
            root, provider_name=PROVIDER, env=_env(home), paths=paths
        ),
        "opencode_database",
    )
    assert row.status == "unknown"
    assert row.remedy == (
        "Install OpenCode, or set OPENPHYSICS_OPENCODE_PATH to the binary you run."
    )


def test_the_reported_database_matching_the_resolved_one_is_ready(
    tmp_path: Path, monkeypatch
) -> None:
    root, home = _project(tmp_path)
    binary = tmp_path / "opencode"
    binary.write_text("#!/bin/sh\n")
    reported = home / ".local" / "share" / "opencode" / "opencode.db"
    monkeypatch.setattr(
        readiness,
        "_run_opencode",
        lambda _exe, args: "1.18.26" if tuple(args) == ("--version",) else str(reported),
    )
    assert _row(_rows(root, home, executable=binary), "opencode_database").status == "ready"


def test_a_silent_db_path_probe_is_unknown_not_a_mismatch(
    tmp_path: Path, monkeypatch
) -> None:
    root, home = _project(tmp_path)
    binary = tmp_path / "opencode"
    binary.write_text("#!/bin/sh\n")
    monkeypatch.setattr(
        readiness,
        "_run_opencode",
        lambda _exe, args: "1.18.26" if tuple(args) == ("--version",) else None,
    )
    assert _row(_rows(root, home, executable=binary), "opencode_database").status == "unknown"


def test_a_path_the_binary_named_is_reported_as_such(tmp_path: Path, monkeypatch) -> None:
    """The adapter asks `opencode db path` and observes the answer, so the row
    confirms evidence rather than an assumption about the install."""
    root, home = _project(tmp_path)
    binary = tmp_path / "opencode"
    binary.write_text("#!/bin/sh\n")
    reported = home / ".local" / "share" / "opencode" / "opencode-local.db"
    monkeypatch.setattr(
        readiness,
        "_run_opencode",
        lambda _exe, args: "1.18.26" if tuple(args) == ("--version",) else str(reported),
    )
    paths = resolve_opencode_paths(env=_env(home), database=str(reported))
    row = _row(
        readiness.readiness_checks(
            root, provider_name=PROVIDER, env=_env(home, executable=binary), paths=paths
        ),
        "opencode_database",
    )
    assert row.status == "ready"
    assert "opencode db path" in row.message
    assert "opencode-local.db" in row.message


def test_a_rule_resolved_path_the_binary_confirms_says_where_it_came_from(
    tmp_path: Path, monkeypatch
) -> None:
    root, home = _project(tmp_path)
    binary = tmp_path / "opencode"
    binary.write_text("#!/bin/sh\n")
    reported = home / ".local" / "share" / "opencode" / "opencode.db"
    monkeypatch.setattr(
        readiness,
        "_run_opencode",
        lambda _exe, args: "1.18.26" if tuple(args) == ("--version",) else str(reported),
    )
    row = _row(_rows(root, home, executable=binary), "opencode_database")
    assert row.status == "ready"
    assert "channel rule" in row.message


def test_a_probe_that_answers_after_a_silent_one_warns_to_restart(
    tmp_path: Path, monkeypatch
) -> None:
    """The path in use is fixed when the adapter resolves its paths. A binary
    that answers now but was silent then leaves observation on the rule's
    guess, and the repair is a restart, not an OPENCODE_DB."""
    root, home = _project(tmp_path)
    binary = tmp_path / "opencode"
    binary.write_text("#!/bin/sh\n")
    reported = home / ".local" / "share" / "opencode" / "opencode-local.db"
    monkeypatch.setattr(
        readiness,
        "_run_opencode",
        lambda _exe, args: "1.18.26" if tuple(args) == ("--version",) else str(reported),
    )
    paths = replace(
        resolve_opencode_paths(env=_env(home)),
        database_source=DATABASE_FROM_RULE_SILENT,
    )
    row = _row(
        readiness.readiness_checks(
            root, provider_name=PROVIDER, env=_env(home, executable=binary), paths=paths
        ),
        "opencode_database",
    )
    assert row.status == "warning"
    assert "did not answer when the adapter resolved its paths" in row.message
    assert row.remedy and "Restart the daemon" in row.remedy


def test_a_stale_binary_named_path_warns_that_the_answer_it_holds_is_older(
    tmp_path: Path, monkeypatch
) -> None:
    """The scenario this unit exists for: the adapter's own probe answered, and
    a later probe answers something else — the environment moved under a path
    that is fixed for the adapter's life."""
    root, home = _project(tmp_path)
    binary = tmp_path / "opencode"
    binary.write_text("#!/bin/sh\n")
    held = home / ".local" / "share" / "opencode" / "opencode-local.db"
    reported = tmp_path / "scratch" / "opencode.db"
    monkeypatch.setattr(
        readiness,
        "_run_opencode",
        lambda _exe, args: "1.18.26" if tuple(args) == ("--version",) else str(reported),
    )
    paths = resolve_opencode_paths(env=_env(home), database=str(held))
    row = _row(
        readiness.readiness_checks(
            root, provider_name=PROVIDER, env=_env(home, executable=binary), paths=paths
        ),
        "opencode_database",
    )
    assert row.status == "warning"
    assert str(reported) in row.message and str(held) in row.message
    assert "answered when the adapter resolved its paths" in row.message
    assert row.remedy and "Restart the daemon" in row.remedy


def test_a_rule_path_nothing_probed_is_not_reported_as_a_failed_probe(
    tmp_path: Path, monkeypatch
) -> None:
    """`readiness_checks` without `paths=`, and an adapter built with
    `probe_database=False`, both resolve by the rule without asking. Telling
    the reader the probe did not answer would be a fabrication — the probe in
    this very call answered."""
    root, home = _project(tmp_path)
    binary = tmp_path / "opencode"
    binary.write_text("#!/bin/sh\n")
    reported = home / ".local" / "share" / "opencode" / "opencode-local.db"
    monkeypatch.setattr(
        readiness,
        "_run_opencode",
        lambda _exe, args: "1.18.26" if tuple(args) == ("--version",) else str(reported),
    )
    row = _row(_rows(root, home, executable=binary), "opencode_database")
    assert row.status == "warning"
    assert "nothing having asked the binary" in row.message
    assert "did not answer" not in row.message
    assert row.remedy and "OPENCODE_DB" in row.remedy


def test_an_answer_that_is_not_a_path_leaves_the_row_unknown(
    tmp_path: Path, monkeypatch
) -> None:
    """A zero exit printing something else is not a disagreement to report as
    one: the row says the binary did not answer the question."""
    root, home = _project(tmp_path)
    binary = tmp_path / "opencode"
    binary.write_text("#!/bin/sh\n")
    monkeypatch.setattr(
        readiness,
        "_run_opencode",
        lambda _exe, args: "1.18.26"
        if tuple(args) == ("--version",)
        else "Error: unable to open database file",
    )
    row = _row(_rows(root, home, executable=binary), "opencode_database")
    assert row.status == "unknown"
    assert "not a database path" in row.message


def test_an_in_memory_database_is_agreement_not_a_path_comparison(
    tmp_path: Path, monkeypatch
) -> None:
    """`opencode db path` answers `:memory:` verbatim, and there is then no file
    on either side to name."""
    root, home = _project(tmp_path)
    binary = tmp_path / "opencode"
    binary.write_text("#!/bin/sh\n")
    monkeypatch.setattr(
        readiness,
        "_run_opencode",
        lambda _exe, args: "1.18.26" if tuple(args) == ("--version",) else ":memory:",
    )
    paths = resolve_opencode_paths(env=_env(home), database=":memory:")
    row = _row(
        readiness.readiness_checks(
            root, provider_name=PROVIDER, env=_env(home, executable=binary), paths=paths
        ),
        "opencode_database",
    )
    assert row.status == "ready"
    assert "in-memory" in row.message


def test_a_silent_probe_over_a_binary_named_path_does_not_unsay_it(
    tmp_path: Path, monkeypatch
) -> None:
    root, home = _project(tmp_path)
    binary = tmp_path / "opencode"
    binary.write_text("#!/bin/sh\n")
    reported = home / ".local" / "share" / "opencode" / "opencode-local.db"
    monkeypatch.setattr(
        readiness,
        "_run_opencode",
        lambda _exe, args: "1.18.26" if tuple(args) == ("--version",) else None,
    )
    paths = resolve_opencode_paths(env=_env(home), database=str(reported))
    row = _row(
        readiness.readiness_checks(
            root, provider_name=PROVIDER, env=_env(home, executable=binary), paths=paths
        ),
        "opencode_database",
    )
    assert row.status == "unknown"
    assert "opencode-local.db" in row.message
    assert "did not answer this time" in row.message


# --- the root-guidance row --------------------------------------------------


def test_the_root_guidance_row_warns_when_no_block_is_installed(
    tmp_path: Path,
) -> None:
    root, home = _project(tmp_path)
    (root / "AGENTS.md").unlink()
    row = _row(_rows(root, home), "opencode_root_guidance")
    assert row.status == "warning"
    assert "not installed" in row.message


def test_the_root_guidance_row_reads_the_file_opencode_reads(tmp_path: Path) -> None:
    """No AGENTS.md: the block belongs in CLAUDE.md, and that is where the row
    looks for it."""
    root, home = _project(tmp_path)
    (root / "AGENTS.md").unlink()
    (root / "CLAUDE.md").write_text(
        render_managed_guidance("# mine\n", "# guidance"), encoding="utf-8"
    )
    row = _row(_rows(root, home), "opencode_root_guidance")
    assert row.status == "ready"
    assert "CLAUDE.md" in row.message


def test_the_root_guidance_row_is_unknown_with_no_staging_copy(
    tmp_path: Path,
) -> None:
    """A fresh clone: the block is in a tracked file, the staging copy under the
    gitignored .openphysics/ tree is not there. Nothing can say the block is
    current, so the row does not claim it is."""
    root, home = _project(tmp_path)
    (root / ".openphysics" / "generated" / "opencode" / "root_guidance.md").unlink()

    row = _row(_rows(root, home), "opencode_root_guidance")
    assert row.status == "unknown"
    assert "root_guidance.md" in row.message
    assert "ecompose" in row.remedy


def test_the_root_guidance_row_warns_when_the_block_drifts_from_the_staging_copy(
    tmp_path: Path,
) -> None:
    """A hand edit, or a root write that fell behind a recompose."""
    root, home = _project(tmp_path)
    (root / "AGENTS.md").write_text(
        render_managed_guidance("", "# stale guidance"), encoding="utf-8"
    )
    row = _row(_rows(root, home), "opencode_root_guidance")
    assert row.status == "warning"
    assert "differs from the generated bundle" in row.message


@pytest.mark.parametrize("flag", ["OPENCODE_DISABLE_CLAUDE_CODE_PROMPT", "OPENCODE_DISABLE_CLAUDE_CODE"])
def test_a_block_in_claude_md_warns_when_the_flag_drops_that_file(
    tmp_path: Path, flag: str
) -> None:
    """The block is where OpenCode would read it, and the flag stops OpenCode
    reading that file at all — so no OpenPhysics guidance reaches a session."""
    root, home = _project(tmp_path)
    (root / "AGENTS.md").unlink()
    (root / "CLAUDE.md").write_text(
        render_managed_guidance("# mine\n", "# guidance"), encoding="utf-8"
    )
    env = _env(home)
    env[flag] = "1"
    rows = readiness.readiness_checks(root, provider_name=PROVIDER, env=env)
    row = _row(rows, "opencode_root_guidance")
    assert row.status == "warning"
    assert "OPENCODE_DISABLE_CLAUDE_CODE_PROMPT" in row.message


# --- the coexistence sweep --------------------------------------------------


def test_a_clean_workspace_sweeps_silently(tmp_path: Path) -> None:
    root, home = _project(tmp_path)
    assert _sweep_ids(_rows(root, home)) == []


def test_a_colliding_claude_skill_blocks(tmp_path: Path) -> None:
    """OpenCode ingests ``.claude/skills`` beside its own tree and keeps whichever
    parse finishes last, per process — the same project then presents two
    different bodies for one name."""
    root, home = _project(tmp_path)
    _write_skill(root / ".claude" / "skills" / "openphysics-git")
    rows = _rows(root, home)
    row = _row(rows, "opencode_coexistence_skill_collision")
    assert row.status == "blocking"
    assert "openphysics-git" in row.message
    assert row.setup_action_id == "opencode.configure"


def test_the_blocking_collision_row_carries_no_dismissal(tmp_path: Path) -> None:
    """Its remedy is configure, which retires first: a race is not something to acknowledge."""
    root, home = _project(tmp_path)
    _write_skill(root / ".claude" / "skills" / "openphysics-git")
    readiness.run_setup_action(
        readiness.DISMISS_ACTION_ID, root, provider_name=PROVIDER, env=_env(home)
    )
    assert "opencode_coexistence_skill_collision" in _sweep_ids(_rows(root, home))


def test_two_same_named_user_skills_are_not_the_blocking_collision(
    tmp_path: Path,
) -> None:
    """The blocking row is the graded exception in `portability.md`: a copy of
    one of *ours* under a name we wrote. A pair of the user's own same-named
    skills is the bleed-in warning, which can be dismissed — the retire pass inside configure
    would have nothing to remove from a name we never wrote."""
    root, home = _project(tmp_path)
    _write_skill(root / ".opencode" / "skill" / "my-own-skill")
    _write_skill(root / ".claude" / "skills" / "my-own-skill")
    ids = _sweep_ids(_rows(root, home))
    assert "opencode_coexistence_skill_collision" not in ids
    row = _row(_rows(root, home), "opencode_coexistence_claude_user_skills")
    assert row.status == "warning"
    assert "my-own-skill" in row.message
    # ... and it is the dismissible affordance the contract prescribes.
    readiness.run_setup_action(
        readiness.DISMISS_ACTION_ID, root, provider_name=PROVIDER, env=_env(home)
    )
    assert _sweep_ids(_rows(root, home)) == []


def test_a_colliding_openphysics_skill_still_blocks_beside_a_user_pair(
    tmp_path: Path,
) -> None:
    """The filter narrows the row to our stems; it does not switch it off."""
    root, home = _project(tmp_path)
    _write_skill(root / ".opencode" / "skill" / "my-own-skill")
    _write_skill(root / ".claude" / "skills" / "my-own-skill")
    _write_skill(root / ".claude" / "skills" / "openphysics-git")
    row = _row(_rows(root, home), "opencode_coexistence_skill_collision")
    assert row.status == "blocking"
    assert "openphysics-git" in row.message
    assert "my-own-skill" not in row.message


def test_a_non_colliding_openphysics_skill_from_a_previous_compose_warns(
    tmp_path: Path,
) -> None:
    root, home = _project(tmp_path)
    _write_skill(root / ".claude" / "skills" / "openphysics-retired-guide")
    row = _row(_rows(root, home), "opencode_coexistence_claude_openphysics_skills")
    assert row.status == "warning"
    assert "openphysics-retired-guide" in row.message
    assert row.setup_action_id == "opencode.configure"


def test_a_users_own_claude_skills_are_reported_as_bleed_in(tmp_path: Path) -> None:
    root, home = _project(tmp_path)
    _write_skill(root / ".claude" / "skills" / "my-own-skill")
    _write_skill(home / ".claude" / "skills" / "another-of-mine")
    row = _row(_rows(root, home), "opencode_coexistence_claude_user_skills")
    assert row.status == "warning"
    assert row.setup_action_id == "opencode.dismiss_coexistence_findings"
    assert "my-own-skill" in row.message


def test_a_global_claude_md_is_reported_unless_an_opencode_agents_md_takes_its_place(
    tmp_path: Path,
) -> None:
    """OpenCode reads the first global instruction file it finds: its own
    ``AGENTS.md`` under the config directory, else ``~/.claude/CLAUDE.md``."""
    root, home = _project(tmp_path)
    (home / ".claude").mkdir(parents=True, exist_ok=True)
    (home / ".claude" / "CLAUDE.md").write_text("global rules\n", encoding="utf-8")
    assert "opencode_coexistence_global_claude_prompt" in _sweep_ids(_rows(root, home))

    config_dir = home / ".config" / "opencode"
    config_dir.mkdir(parents=True)
    (config_dir / "AGENTS.md").write_text("global opencode rules\n", encoding="utf-8")
    assert "opencode_coexistence_global_claude_prompt" not in _sweep_ids(_rows(root, home))


def test_a_users_claude_md_shadowed_by_an_agents_md_warns(tmp_path: Path) -> None:
    """The user's own rules go unread: OpenCode stops at the first root guidance
    file it finds."""
    root, home = _project(tmp_path)
    (root / "AGENTS.md").write_text("# project\n", encoding="utf-8")
    (root / "CLAUDE.md").write_text(
        "<!-- USER RULES -->\nAlways cite the lemma.\n", encoding="utf-8"
    )
    row = _row(_rows(root, home), "opencode_coexistence_shadowed_claude_md")
    assert row.status == "warning"
    assert row.setup_action_id == "opencode.dismiss_coexistence_findings"


def test_a_claude_md_holding_only_openphysics_content_is_not_reported_as_unread(
    tmp_path: Path,
) -> None:
    from openphysics.providers.claude_code.setup_actions import ensure_claude_md_import

    root, home = _project(tmp_path)
    (root / "AGENTS.md").write_text("# project\n", encoding="utf-8")
    ensure_claude_md_import(root)
    assert "opencode_coexistence_shadowed_claude_md" not in _sweep_ids(_rows(root, home))


def test_a_claude_md_holding_our_own_guidance_block_is_not_reported_as_unread(
    tmp_path: Path,
) -> None:
    """A CLAUDE.md left carrying a guidance block from a compose that landed
    there before an AGENTS.md appeared is ours, not user content going unread."""
    root, home = _project(tmp_path)
    (root / "CLAUDE.md").write_text(
        render_managed_guidance("", "# guidance"), encoding="utf-8"
    )
    assert "opencode_coexistence_shadowed_claude_md" not in _sweep_ids(_rows(root, home))


def test_no_agents_md_is_created_over_a_users_claude_md(tmp_path: Path) -> None:
    """The placement rule is what keeps the shadow row from firing on a file
    OpenPhysics would otherwise have created: with only a CLAUDE.md in the
    workspace, the block goes there and no AGENTS.md appears."""
    import copy

    from openphysics.adapters import regenerate
    from openphysics.project import DEFAULT_CONFIG

    root = tmp_path / "project"
    home = tmp_path / "home"
    root.mkdir(parents=True)
    home.mkdir()
    (root / "CLAUDE.md").write_text("# mine\n\nAlways cite the lemma.\n", encoding="utf-8")
    config = copy.deepcopy(DEFAULT_CONFIG)
    staff = [member for member in config["staff"] if member.get("slot") == "main"]
    regenerate(root, staff=staff, capabilities=config["capabilities"], harnesses=("opencode",))

    assert not (root / "AGENTS.md").exists()
    assert "opencode_coexistence_shadowed_claude_md" not in _sweep_ids(_rows(root, home))
    assert _row(_rows(root, home), "opencode_root_guidance").status == "ready"


def test_previous_harness_artifacts_are_reported_with_the_agents_md_block_first(
    tmp_path: Path,
) -> None:
    """The leading sentence says where the block is and what it costs. It does
    not name a marker pair: a project switched from Claude Code carries that
    harness's managed *import* block in the file OpenCode reads, and the row
    does not establish which pair it found."""
    root, home = _project(tmp_path)
    _write_codex_artifacts(root)
    row = _row(_rows(root, home), "opencode_coexistence_previous_harness")
    assert row.status == "warning"
    assert row.message.startswith("AGENTS.md is the root guidance file OpenCode reads")
    assert "guidance block" not in row.message
    assert ".codex/agents" in row.message


def test_an_orphaned_block_from_a_placement_flip_is_not_called_another_harnesss(
    tmp_path: Path,
) -> None:
    """Compose into CLAUDE.md, then an AGENTS.md appears and the target flips.
    The block left in CLAUDE.md is OpenCode's own earlier compose, and the row
    must not send the user hunting for a harness that was never involved."""
    root, home = _project(tmp_path)
    (root / "AGENTS.md").unlink()
    (root / "CLAUDE.md").write_text(
        render_managed_guidance("", "an earlier body"), encoding="utf-8"
    )
    (root / "AGENTS.md").write_text(
        render_managed_guidance("", "# guidance"), encoding="utf-8"
    )

    row = _row(_rows(root, home), "opencode_coexistence_previous_harness")
    assert "CLAUDE.md" in row.message
    assert "previous harness" not in row.message
    assert row.label == "Artifacts from an earlier compose or configure"
    assert row.message == (
        "This workspace still carries OpenPhysics artifacts an earlier compose or "
        "configure wrote: CLAUDE.md."
    )


def _write_codex_artifacts(root: Path) -> None:
    from openphysics.providers.root_guidance import (
        MANAGED_GUIDANCE_FOOTER,
        MANAGED_GUIDANCE_HEADER,
    )

    (root / "AGENTS.md").write_text(
        "# mine\n\n"
        f"{MANAGED_GUIDANCE_HEADER}\ngenerated guidance\n"
        f"{MANAGED_GUIDANCE_FOOTER}\n",
        encoding="utf-8",
    )
    agents = root / ".codex" / "agents"
    agents.mkdir(parents=True)
    (agents / "openphysics-analyst.toml").write_text(
        'name = "openphysics-analyst"\ndescription = "x"\n', encoding="utf-8"
    )
    _write_skill(root / ".codex" / "skills" / "openphysics-git")


# --- dismissal --------------------------------------------------------------


def test_a_dismissal_silences_the_findings_it_covered(tmp_path: Path) -> None:
    root, home = _project(tmp_path)
    _write_skill(root / ".claude" / "skills" / "my-own-skill")
    _write_codex_artifacts(root)
    assert len(_sweep_ids(_rows(root, home))) == 2

    result = readiness.run_setup_action(
        readiness.DISMISS_ACTION_ID, root, provider_name=PROVIDER, env=_env(home)
    )
    assert result.changed_files == [readiness.dismissals_path(root)]
    assert _sweep_ids(_rows(root, home)) == []


def test_a_dismissed_finding_returns_when_its_facts_change(tmp_path: Path) -> None:
    """The dismissal covers the situation the human looked at, not the row's
    name."""
    root, home = _project(tmp_path)
    _write_skill(root / ".claude" / "skills" / "my-own-skill")
    readiness.run_setup_action(
        readiness.DISMISS_ACTION_ID, root, provider_name=PROVIDER, env=_env(home)
    )
    assert _sweep_ids(_rows(root, home)) == []

    _write_skill(root / ".claude" / "skills" / "a-second-of-mine")
    assert _sweep_ids(_rows(root, home)) == ["opencode_coexistence_claude_user_skills"]


def test_a_dismissal_is_scoped_to_one_provider(tmp_path: Path) -> None:
    root, home = _project(tmp_path)
    _write_skill(root / ".claude" / "skills" / "my-own-skill")
    readiness.run_setup_action(
        readiness.DISMISS_ACTION_ID, root, provider_name=PROVIDER, env=_env(home)
    )
    record = json.loads(readiness.dismissals_path(root).read_text(encoding="utf-8"))
    assert set(record) == {PROVIDER}
    assert readiness.load_dismissals(root, provider_name="codex") == {}


def test_a_damaged_dismissal_record_surfaces_the_warnings_again(tmp_path: Path) -> None:
    root, home = _project(tmp_path)
    _write_skill(root / ".claude" / "skills" / "my-own-skill")
    readiness.run_setup_action(
        readiness.DISMISS_ACTION_ID, root, provider_name=PROVIDER, env=_env(home)
    )
    readiness.dismissals_path(root).write_text("{ truncated", encoding="utf-8")
    assert _sweep_ids(_rows(root, home)) == ["opencode_coexistence_claude_user_skills"]


def test_dismissing_with_nothing_open_clears_the_record(tmp_path: Path) -> None:
    root, home = _project(tmp_path)
    _write_skill(root / ".claude" / "skills" / "my-own-skill")
    readiness.run_setup_action(
        readiness.DISMISS_ACTION_ID, root, provider_name=PROVIDER, env=_env(home)
    )
    (root / ".claude" / "skills" / "my-own-skill" / "SKILL.md").unlink()
    readiness.run_setup_action(
        readiness.DISMISS_ACTION_ID, root, provider_name=PROVIDER, env=_env(home)
    )
    assert readiness.load_dismissals(root, provider_name=PROVIDER) == {}


# --- setup actions ----------------------------------------------------------


def test_configure_writes_the_owned_keys_and_the_discovery_directories(
    tmp_path: Path,
) -> None:
    root = tmp_path / "project"
    (root / ".openphysics").mkdir(parents=True)
    result = readiness.run_setup_action(
        readiness.CONFIGURE_ACTION_ID, root, provider_name=PROVIDER
    )
    config_path = opencode_config.project_opencode_config_path(root)
    assert result.changed_files == [config_path]
    written = json.loads(config_path.read_text(encoding="utf-8"))
    assert opencode_config.MCP_SERVER_KEY in written["mcp"]
    assert "instructions" not in written
    assert written["plugin"] == [_plugin_spec()]
    assert (root / ".opencode" / "agent").is_dir()
    assert (root / ".opencode" / "skill").is_dir()
    assert "next turn" in result.message


def test_the_qualified_action_id_is_accepted_too(tmp_path: Path) -> None:
    root = tmp_path / "project"
    (root / ".openphysics").mkdir(parents=True)
    result = readiness.run_setup_action(
        f"{PROVIDER}.{readiness.CONFIGURE_ACTION_ID}", root, provider_name=PROVIDER
    )
    assert result.action_id == readiness.CONFIGURE_ACTION_ID


def test_an_unknown_action_is_refused(tmp_path: Path) -> None:
    root = tmp_path / "project"
    (root / ".openphysics").mkdir(parents=True)
    with pytest.raises(ValueError, match="Unsupported OpenCode setup action"):
        readiness.run_setup_action("polish_the_brass", root, provider_name=PROVIDER)


def test_setup_is_refused_in_the_authoring_checkout(tmp_path: Path, monkeypatch) -> None:
    """Authoring mode never offers or executes provider setup: the checkout is
    not a research project, and its ``.claude``/``AGENTS.md`` belong to whoever
    works on OpenPhysics."""
    import openphysics.authoring_mode as authoring_mode

    root, home = _project(tmp_path)
    monkeypatch.setattr(authoring_mode, "detect_authoring_mode", lambda _root: True)
    for action in (readiness.CONFIGURE_ACTION_ID, readiness.DISMISS_ACTION_ID):
        with pytest.raises(ValueError, match="authoring checkout"):
            readiness.run_setup_action(action, root, provider_name=PROVIDER)


def test_authoring_readiness_is_the_preview_row_and_the_binary(
    tmp_path: Path, monkeypatch
) -> None:
    import openphysics.authoring_mode as authoring_mode

    root, home = _project(tmp_path)
    _write_skill(root / ".claude" / "skills" / "openphysics-git")
    monkeypatch.setattr(authoring_mode, "detect_authoring_mode", lambda _root: True)
    ids = [row.id for row in _rows(root, home)]
    assert ids == ["authoring_preview", "opencode_binary"]


# --- retirement -------------------------------------------------------------


def test_listing_the_retirable_artifacts_changes_nothing(tmp_path: Path) -> None:
    root, home = _project(tmp_path)
    _write_codex_artifacts(root)
    _write_skill(root / ".claude" / "skills" / "openphysics-git")
    before = sorted(str(p) for p in root.rglob("*"))

    found = _retire.retirable_artifacts(root, incoming=_retire.OPENCODE_1)
    assert sorted(str(p) for p in root.rglob("*")) == before
    assert any(
        ".codex/agents/openphysics-analyst.toml" in artifact.describe(root)
        for artifact in found
    )


def test_configure_retires_first_and_says_what_it_took(tmp_path: Path) -> None:
    """Retiring is not an action of its own: configure runs the pass before it
    writes the owned keys, and its result carries what the pass took."""
    root, home = _project(tmp_path)
    _write_codex_artifacts(root)
    stale = _write_skill(root / ".claude" / "skills" / "openphysics-git")

    result = readiness.run_setup_action(
        readiness.CONFIGURE_ACTION_ID, root, provider_name=PROVIDER
    )
    assert not stale.exists()
    assert any("openphysics-git" in item for item in result.metadata["retired"])
    assert "Retired" in result.message
    assert stale in result.changed_files
    assert "openphysics" in json.loads(
        opencode_config.project_opencode_config_path(root).read_text(encoding="utf-8")
    )["mcp"]
    assert readiness.setup_actions(provider_name=PROVIDER)[0].id == "opencode.configure"
    assert {action.id for action in readiness.setup_actions(provider_name=PROVIDER)} == {
        "opencode.configure",
        "opencode.dismiss_coexistence_findings",
    }


def test_retirement_takes_only_marker_verified_artifacts(tmp_path: Path) -> None:
    """For a skill, namespace alone is not the marker: a directory that does
    not name itself in its ``SKILL.md``, and one carrying a second file, stay.
    A Codex agent TOML is verified by its ``openphysics-`` stem, the namespace
    the Codex adapter's own sweep removes by, so one whose ``name`` differs
    goes, and a TOML outside the namespace stays."""
    root, home = _project(tmp_path)
    _write_codex_artifacts(root)
    ours = _write_skill(root / ".claude" / "skills" / "openphysics-git")

    mislabelled = _write_skill(
        root / ".claude" / "skills" / "openphysics-borrowed", name="something-else"
    )
    with_extra = _write_skill(root / ".claude" / "skills" / "openphysics-extended")
    (with_extra / "reference.md").write_text("mine\n", encoding="utf-8")
    namespaced = root / ".codex" / "agents" / "openphysics-mine.toml"
    namespaced.write_text('name = "totally-different"\n', encoding="utf-8")
    hand_written = root / ".codex" / "agents" / "mine.toml"
    hand_written.write_text('name = "openphysics-mine"\n', encoding="utf-8")

    _retire.retire_previous_harness(root, incoming=_retire.OPENCODE_1)

    assert not ours.exists()
    assert not (root / ".codex" / "agents" / "openphysics-analyst.toml").exists()
    assert not (root / ".codex" / "skills" / "openphysics-git").exists()
    assert not namespaced.exists()
    assert mislabelled.is_dir()
    assert with_extra.is_dir()
    assert hand_written.is_file()


def test_retirement_takes_the_managed_block_and_leaves_the_prose(tmp_path: Path) -> None:
    root, home = _project(tmp_path)
    _write_codex_artifacts(root)
    _retire.retire_previous_harness(root, incoming=_retire.OPENCODE_1)
    remaining = (root / "AGENTS.md").read_text(encoding="utf-8")
    assert remaining.strip() == "# mine"


def test_retirement_takes_the_claude_md_import_block(tmp_path: Path) -> None:
    from openphysics.providers.claude_code.setup_actions import ensure_claude_md_import

    root, home = _project(tmp_path)
    ensure_claude_md_import(root)
    (root / "CLAUDE.md").write_text(
        (root / "CLAUDE.md").read_text(encoding="utf-8") + "\nMy own rule.\n",
        encoding="utf-8",
    )
    _retire.retire_previous_harness(root, incoming=_retire.OPENCODE_1)
    remaining = (root / "CLAUDE.md").read_text(encoding="utf-8")
    assert "@.openphysics/generated/claude_code/CLAUDE.md" not in remaining
    assert "My own rule." in remaining
    assert "<!-- USER RULES -->" in remaining


def test_retirement_leaves_the_block_this_composition_wrote(tmp_path: Path) -> None:
    """The guidance block in the file OpenCode reads is the active adapter's own
    — it rewrites it on every compose — so taking it would delete the guidance
    the running harness reads."""
    root, home = _project(tmp_path)
    before = (root / "AGENTS.md").read_text(encoding="utf-8")

    assert _retire.retirable_artifacts(root, incoming=_retire.OPENCODE_1) == []
    _retire.retire_previous_harness(root, incoming=_retire.OPENCODE_1)
    assert (root / "AGENTS.md").read_text(encoding="utf-8") == before
    assert "opencode_coexistence_previous_harness" not in _sweep_ids(_rows(root, home))


def test_retirement_without_a_staging_copy_leaves_the_target_files_guidance(
    tmp_path: Path,
) -> None:
    """A fresh clone: the tracked root file carries the active adapter's own
    block and the gitignored staging copy is absent, so nothing tells that block
    from a previous compose's. The file OpenCode reads then keeps every guidance
    block for the next compose to replace in place; the other marker pairs, and
    a guidance block in any other file, are still taken."""
    from openphysics.providers.claude_code.setup_actions import (
        _OPENPHYSICS_IMPORT_BLOCK_FOOTER,
        _OPENPHYSICS_IMPORT_BLOCK_HEADER,
    )

    root, home = _project(tmp_path)
    (root / ".openphysics" / "generated" / "opencode" / "root_guidance.md").unlink()
    (root / "CLAUDE.md").write_text(
        f"{_OPENPHYSICS_IMPORT_BLOCK_HEADER}\n@include\n{_OPENPHYSICS_IMPORT_BLOCK_FOOTER}\n",
        encoding="utf-8",
    )
    before = (root / "AGENTS.md").read_text(encoding="utf-8")

    found = _retire.retirable_artifacts(root, incoming=_retire.OPENCODE_1)
    assert [artifact.path.name for artifact in found] == ["CLAUDE.md"]
    _retire.retire_previous_harness(root, incoming=_retire.OPENCODE_1)
    assert (root / "AGENTS.md").read_text(encoding="utf-8") == before
    assert _OPENPHYSICS_IMPORT_BLOCK_HEADER not in (root / "CLAUDE.md").read_text(
        encoding="utf-8"
    )


def test_retirement_takes_a_block_that_no_longer_matches_the_composition(
    tmp_path: Path,
) -> None:
    """A block the staging copy does not match is a previous compose's — the
    other harness's, or ours from before this one — and is offered like any
    other artifact."""
    root, home = _project(tmp_path)
    (root / "AGENTS.md").write_text(
        render_managed_guidance("# mine\n", "guidance from somewhere else"),
        encoding="utf-8",
    )
    _retire.retire_previous_harness(root, incoming=_retire.OPENCODE_1)
    assert (root / "AGENTS.md").read_text(encoding="utf-8").strip() == "# mine"


def test_one_claude_md_carrying_both_our_blocks_is_taken_in_one_pass(
    tmp_path: Path,
) -> None:
    """A CLAUDE.md can carry both marker pairs: Claude Code's managed import and
    a guidance block from a compose that landed there. They come out in one
    rewrite, reported once, with the prose between them kept."""
    from openphysics.providers.claude_code.setup_actions import ensure_claude_md_import

    root, home = _project(tmp_path)
    # No AGENTS.md, so CLAUDE.md is the file OpenCode reads.
    (root / "AGENTS.md").unlink()
    ensure_claude_md_import(root)
    (root / "CLAUDE.md").write_text(
        render_managed_guidance(
            (root / "CLAUDE.md").read_text(encoding="utf-8") + "\nMy own rule.\n",
            "guidance from an earlier compose",
        ),
        encoding="utf-8",
    )

    result = _retire.retire_previous_harness(root, incoming=_retire.OPENCODE_1)
    remaining = (root / "CLAUDE.md").read_text(encoding="utf-8")
    assert "guidance from an earlier compose" not in remaining
    assert "@.openphysics/generated/claude_code/CLAUDE.md" not in remaining
    assert "My own rule." in remaining
    assert len([name for name in result.metadata["artifacts"] if "CLAUDE.md" in name]) == 1


def test_retirement_takes_every_copy_of_a_repeated_block_and_says_how_many(
    tmp_path: Path,
) -> None:
    """A file carrying two stale copies of one marker pair comes back with
    neither, and the result counts them rather than reporting one removal."""
    from openphysics.providers.root_guidance import (
        MANAGED_GUIDANCE_FOOTER,
        MANAGED_GUIDANCE_HEADER,
    )

    root, home = _project(tmp_path)
    (root / "AGENTS.md").unlink()
    (root / "CLAUDE.md").write_text(
        "pre prose\n\n"
        f"{MANAGED_GUIDANCE_HEADER}\nold block A\n{MANAGED_GUIDANCE_FOOTER}\n\n"
        "middle prose\n\n"
        f"{MANAGED_GUIDANCE_HEADER}\nold block B\n{MANAGED_GUIDANCE_FOOTER}\n\n"
        "post prose\n",
        encoding="utf-8",
    )

    result = _retire.retire_previous_harness(root, incoming=_retire.OPENCODE_1)

    remaining = (root / "CLAUDE.md").read_text(encoding="utf-8")
    assert "old block A" not in remaining
    assert "old block B" not in remaining, "the second copy was left behind"
    for prose in ("pre prose", "middle prose", "post prose"):
        assert prose in remaining
    assert result.metadata["artifacts"] == [
        "CLAUDE.md (2 OpenPhysics managed guidance blocks)"
    ]


def test_a_stale_block_ahead_of_the_live_one_is_the_only_thing_taken(
    tmp_path: Path,
) -> None:
    """Which block is live is a question about content, not file order. A stale
    copy sitting *before* the live one is a candidate; the live one is not."""
    from openphysics.providers.root_guidance import (
        MANAGED_GUIDANCE_FOOTER,
        MANAGED_GUIDANCE_HEADER,
    )

    root, home = _project(tmp_path)
    (root / "AGENTS.md").write_text(
        f"{MANAGED_GUIDANCE_HEADER}\nSTALE\n{MANAGED_GUIDANCE_FOOTER}\n\n"
        f"{MANAGED_GUIDANCE_HEADER}\n# guidance\n{MANAGED_GUIDANCE_FOOTER}\n",
        encoding="utf-8",
    )

    preview = [artifact.describe(root) for artifact in _retire.retirable_artifacts(root, incoming=_retire.OPENCODE_1)]
    result = _retire.retire_previous_harness(root, incoming=_retire.OPENCODE_1)

    expected = ["AGENTS.md (OpenPhysics managed guidance block)"]
    assert preview == expected, "the scan miscounted"
    assert result.metadata["artifacts"] == expected
    remaining = (root / "AGENTS.md").read_text(encoding="utf-8")
    assert "STALE" not in remaining
    assert "# guidance" in remaining, "the live block was taken with the stale one"
    assert _row(_rows(root, home), "opencode_root_guidance").status == "ready"


def test_stale_blocks_on_both_sides_of_the_live_one_are_taken(
    tmp_path: Path,
) -> None:
    """Three blocks, the live one in the middle: two are taken, counted as two,
    and the live one is left where it sits."""
    from openphysics.providers.root_guidance import (
        MANAGED_GUIDANCE_FOOTER,
        MANAGED_GUIDANCE_HEADER,
    )

    root, home = _project(tmp_path)
    (root / "AGENTS.md").write_text(
        "PRE PROSE\n\n"
        f"{MANAGED_GUIDANCE_HEADER}\nSTALE ONE\n{MANAGED_GUIDANCE_FOOTER}\n\n"
        "MID PROSE\n\n"
        f"{MANAGED_GUIDANCE_HEADER}\n# guidance\n{MANAGED_GUIDANCE_FOOTER}\n\n"
        "MID2 PROSE\n\n"
        f"{MANAGED_GUIDANCE_HEADER}\nSTALE TWO\n{MANAGED_GUIDANCE_FOOTER}\n\n"
        "POST PROSE\n",
        encoding="utf-8",
    )

    result = _retire.retire_previous_harness(root, incoming=_retire.OPENCODE_1)

    assert result.metadata["artifacts"] == [
        "AGENTS.md (2 OpenPhysics managed guidance blocks)"
    ]
    remaining = (root / "AGENTS.md").read_text(encoding="utf-8")
    assert "STALE ONE" not in remaining and "STALE TWO" not in remaining
    assert "# guidance" in remaining
    for prose in ("PRE PROSE", "MID PROSE", "MID2 PROSE", "POST PROSE"):
        assert prose in remaining


def test_a_stale_duplicate_goes_and_the_current_block_stays(tmp_path: Path) -> None:
    """The file OpenCode reads can carry the block this composition wrote *and*
    a stale copy. Retire takes the stale one and puts the current one back."""
    from openphysics.providers.root_guidance import (
        MANAGED_GUIDANCE_FOOTER,
        MANAGED_GUIDANCE_HEADER,
    )

    root, home = _project(tmp_path)
    (root / "AGENTS.md").write_text(
        "# mine\n\n"
        f"{MANAGED_GUIDANCE_HEADER}\n# guidance\n{MANAGED_GUIDANCE_FOOTER}\n\n"
        f"{MANAGED_GUIDANCE_HEADER}\nstale duplicate\n{MANAGED_GUIDANCE_FOOTER}\n",
        encoding="utf-8",
    )

    _retire.retire_previous_harness(root, incoming=_retire.OPENCODE_1)

    remaining = (root / "AGENTS.md").read_text(encoding="utf-8")
    assert "stale duplicate" not in remaining
    assert "# guidance" in remaining, "the current block was taken with the stale one"
    assert "# mine" in remaining
    assert _row(_rows(root, home), "opencode_root_guidance").status == "ready"


def test_retirement_never_touches_the_active_harness_tree(tmp_path: Path) -> None:
    root, home = _project(tmp_path)
    _write_skill(root / ".claude" / "skills" / "openphysics-git")
    _retire.retire_previous_harness(root, incoming=_retire.OPENCODE_1)
    assert (root / ".opencode" / "skill" / "openphysics-git" / "SKILL.md").is_file()
    assert (root / ".opencode" / "agent" / "openphysics-main.md").is_file()


def test_retirement_with_nothing_to_take_says_so(tmp_path: Path) -> None:
    root, home = _project(tmp_path)
    result = _retire.retire_previous_harness(root, incoming=_retire.OPENCODE_1)
    assert result.changed_files == []
    assert result.metadata["artifacts"] == []


# --- unreadable directories -------------------------------------------------

#: `chmod 0` does not bite for root, so the locked-directory cases mean nothing
#: there.
_needs_mode_bits = pytest.mark.skipif(
    os.name != "posix" or os.geteuid() == 0,
    reason="permission bits do not restrict this user",
)


@_needs_mode_bits
@pytest.mark.parametrize(
    "locked",
    [".claude/skills", ".opencode/skill", ".opencode/agent", "global"],
)
def test_an_unreadable_directory_costs_one_row_not_the_envelope(
    tmp_path: Path, locked: str
) -> None:
    """Readiness is a set of independent surfaces. One tree that cannot be
    listed must not collapse the other nine rows into a single opaque failure."""
    root, home = _project(tmp_path)
    if locked == "global":
        target = _write_skill(home / ".claude" / "skills" / "mine").parent
    else:
        target = root.joinpath(*locked.split("/"))
        target.mkdir(parents=True, exist_ok=True)
    target.chmod(0o000)
    try:
        rows = _rows(root, home)
    finally:
        target.chmod(0o755)

    assert len(rows) >= 8
    unreadable = _row(rows, "opencode_unreadable_paths")
    assert unreadable.status == "warning"
    assert unreadable.label == "Unreadable paths"
    assert str(target) in unreadable.message


@_needs_mode_bits
def test_an_unreadable_native_tree_is_unknown_not_empty(tmp_path: Path) -> None:
    """"No skills are rendered" is a false statement about a directory nobody
    could look inside."""
    root, home = _project(tmp_path)
    skills = root / ".opencode" / "skill"
    skills.chmod(0o000)
    try:
        rows = _rows(root, home)
    finally:
        skills.chmod(0o755)
    row = _row(rows, "opencode_skills")
    assert row.status == "unknown"
    assert str(skills) in row.message


@_needs_mode_bits
def test_an_unreadable_agents_tree_is_unknown_not_empty(tmp_path: Path) -> None:
    root, home = _project(tmp_path)
    agents = root / ".opencode" / "agent"
    agents.chmod(0o000)
    try:
        row = _row(_rows(root, home), "opencode_agents")
    finally:
        agents.chmod(0o755)
    assert row.status == "unknown"
    assert str(agents) in row.message


@_needs_mode_bits
def test_a_locked_marker_named_child_stops_no_setup_action(tmp_path: Path) -> None:
    """The parent lists fine and the child does not: the walk that verifies a
    marker is the one that reaches it."""
    root, home = _project(tmp_path)
    locked = root / ".claude" / "skills" / "openphysics-locked"
    locked.mkdir(parents=True)
    (locked / "SKILL.md").write_text("---\nname: openphysics-locked\n---\n")
    locked.chmod(0o000)
    try:
        rows = _rows(root, home)
        assert str(locked) in _row(rows, "opencode_unreadable_paths").message
        for action in (readiness.CONFIGURE_ACTION_ID, readiness.DISMISS_ACTION_ID):
            result = readiness.run_setup_action(
                action, root, provider_name=PROVIDER, env=_env(home)
            )
            assert result.action_id == action
        # Unverifiable is not ours: the locked directory survives the retire
        # pass configure runs.
        assert locked.exists()
    finally:
        locked.chmod(0o755)


def test_retirement_keeps_the_paragraphs_around_a_block_apart(tmp_path: Path) -> None:
    """The block alone is taken — its span and the newline that terminates it —
    so the user's paragraphs above and below it stay two paragraphs and every
    other byte in the file is exactly where it was."""
    from openphysics.providers.root_guidance import (
        MANAGED_GUIDANCE_FOOTER,
        MANAGED_GUIDANCE_HEADER,
    )

    root, home = _project(tmp_path)
    (root / "AGENTS.md").write_text(
        "# Title\n\n\nAbove.\n\n"
        f"{MANAGED_GUIDANCE_HEADER}\nstale guidance\n{MANAGED_GUIDANCE_FOOTER}\n\n"
        "Below.\n",
        encoding="utf-8",
    )
    _retire.retire_previous_harness(root, incoming=_retire.OPENCODE_1)
    assert (root / "AGENTS.md").read_text(encoding="utf-8") == (
        "# Title\n\n\nAbove.\n\n\nBelow.\n"
    )

    # A block that closes the file leaves the prose above it as it was,
    # including the blank line that separated the two.
    (root / "AGENTS.md").write_text(
        f"Prose.\n\n{MANAGED_GUIDANCE_HEADER}\nstale\n{MANAGED_GUIDANCE_FOOTER}\n",
        encoding="utf-8",
    )
    _retire.retire_previous_harness(root, incoming=_retire.OPENCODE_1)
    assert (root / "AGENTS.md").read_text(encoding="utf-8") == "Prose.\n\n"

    # A block between two lines of one paragraph does not silently join them,
    # and does not gain a paragraph break either.
    (root / "AGENTS.md").write_text(
        f"Line one\n{MANAGED_GUIDANCE_HEADER}\nstale\n{MANAGED_GUIDANCE_FOOTER}\nLine two\n",
        encoding="utf-8",
    )
    _retire.retire_previous_harness(root, incoming=_retire.OPENCODE_1)
    assert (root / "AGENTS.md").read_text(encoding="utf-8") == "Line one\nLine two\n"


@_needs_mode_bits
def test_retirement_names_what_it_could_not_examine(tmp_path: Path) -> None:
    root, home = _project(tmp_path)
    _write_codex_artifacts(root)
    skills = root / ".claude" / "skills"
    skills.mkdir(parents=True, exist_ok=True)
    skills.chmod(0o000)
    try:
        result = _retire.retire_previous_harness(root, incoming=_retire.OPENCODE_1)
    finally:
        skills.chmod(0o755)
    assert ".claude/skills" in result.metadata["unexamined"]
    assert "could not be examined" in result.message.lower()


# --- a link is what it leads to ------------------------------------------------


@pytest.mark.skipif(os.name != "posix", reason="symlink semantics are POSIX here")
def test_retirement_takes_a_skill_inside_a_skills_tree_symlinked_out_of_the_project(
    tmp_path: Path,
) -> None:
    """A skills tree linked out of the project is the tree it leads to: the
    skill inside it is taken there, and the link stays."""
    root, home = _project(tmp_path)
    library = _write_skill(home / ".claude" / "skills" / "openphysics-git")
    (root / ".claude").mkdir(parents=True, exist_ok=True)
    (root / ".claude" / "skills").symlink_to(home / ".claude" / "skills")

    found = _retire.retirable_artifacts(root, incoming=_retire.OPENCODE_1)
    assert [artifact.describe(root) for artifact in found] == [
        ".claude/skills/openphysics-git (SKILL.md frontmatter name: openphysics-git)"
    ]

    result = _retire.retire_previous_harness(root, incoming=_retire.OPENCODE_1)
    assert result.metadata["failed"] == []
    assert not library.exists()
    assert (root / ".claude" / "skills").is_symlink()


@pytest.mark.skipif(os.name != "posix", reason="symlink semantics are POSIX here")
def test_retirement_removes_a_symlinked_skill_directory_and_leaves_its_target(
    tmp_path: Path,
) -> None:
    root, home = _project(tmp_path)
    library = _write_skill(home / "library" / "openphysics-git")
    (root / ".claude" / "skills").mkdir(parents=True)
    (root / ".claude" / "skills" / "openphysics-git").symlink_to(library)

    result = _retire.retire_previous_harness(root, incoming=_retire.OPENCODE_1)
    assert result.metadata["artifacts"] == [
        ".claude/skills/openphysics-git (a symlink; its target is left)"
    ]
    assert result.metadata["failed"] == []
    assert (library / "SKILL.md").is_file()
    assert not os.path.lexists(root / ".claude" / "skills" / "openphysics-git")


# --- the global-only collision ---------------------------------------------


def test_a_home_only_collision_offers_no_action_and_says_what_does_resolve_it(
    tmp_path: Path,
) -> None:
    """The retire pass inside configure reaches project artifacts only, so a row with no
    project copy to clear must not name it."""
    root, home = _project(tmp_path)
    _write_skill(home / ".claude" / "skills" / "openphysics-git")

    row = _row(_rows(root, home), "opencode_coexistence_skill_collision")
    assert row.status == "blocking"
    assert row.setup_action_id is None
    assert row.remedy.startswith("The copy under your home directory")
    assert "Retire the previous harness" not in row.remedy
    assert "OPENCODE_DISABLE_CLAUDE_CODE_SKILLS=1" in row.remedy
    assert "as seen by the OpenPhysics daemon" in row.remedy


def test_a_collision_on_both_sides_names_the_action_and_the_home_copy(
    tmp_path: Path,
) -> None:
    root, home = _project(tmp_path)
    _write_skill(home / ".claude" / "skills" / "openphysics-git")
    _write_skill(root / ".claude" / "skills" / "openphysics-git")

    row = _row(_rows(root, home), "opencode_coexistence_skill_collision")
    assert row.setup_action_id == "opencode.configure"
    assert row.remedy.startswith("Run 'Configure OpenCode for this project'")
    assert "under your home directory" in row.remedy


# --- the OPENCODE_DISABLE_* flags ------------------------------------------


@pytest.mark.parametrize(
    "flag",
    [
        "OPENCODE_DISABLE_CLAUDE_CODE_SKILLS",
        "OPENCODE_DISABLE_EXTERNAL_SKILLS",
        "OPENCODE_DISABLE_CLAUDE_CODE",
    ],
)
def test_a_skills_kill_switch_clears_every_claude_skills_finding(
    tmp_path: Path, flag: str
) -> None:
    """Following the row's own advice has to clear the row: with the flag set,
    OpenCode does not read `.claude/skills`, so there is no race and no bleed."""
    root, home = _project(tmp_path)
    _write_skill(root / ".claude" / "skills" / "openphysics-git")  # collision
    _write_skill(root / ".claude" / "skills" / "openphysics-retired")  # stale
    _write_skill(root / ".claude" / "skills" / "my-own-skill")  # bleed-in

    assert set(_sweep_ids(_rows(root, home))) == {
        "opencode_coexistence_skill_collision",
        "opencode_coexistence_claude_openphysics_skills",
        "opencode_coexistence_claude_user_skills",
    }

    env = _env(home)
    env[flag] = "1"
    silenced = readiness.readiness_checks(root, provider_name=PROVIDER, env=env)
    assert _sweep_ids(silenced) == []


@pytest.mark.parametrize("value", ["true", "yes", "on", "1", "y"])
def test_the_kill_switch_reads_the_values_opencode_reads(
    tmp_path: Path, value: str
) -> None:
    """OpenCode's flags decode through Effect's `Boolean` schema, whose true
    literals are exactly these five."""
    root, home = _project(tmp_path)
    _write_skill(root / ".claude" / "skills" / "my-own-skill")
    env = _env(home)
    env["OPENCODE_DISABLE_CLAUDE_CODE_SKILLS"] = value
    assert _sweep_ids(readiness.readiness_checks(root, provider_name=PROVIDER, env=env)) == []


@pytest.mark.parametrize(
    "value", ["0", "false", "", "maybe", "TRUE", "Yes", "ON", " 1 ", "Y", "true "]
)
def test_a_spelling_opencode_rejects_leaves_the_finding_standing(
    tmp_path: Path, value: str
) -> None:
    """The literal match is case-sensitive and untrimmed, so `TRUE` and `" 1 "`
    leave OpenCode reading `.claude/skills`. Silencing the row on a value the
    harness itself rejects would report a hazard as resolved while it is live."""
    root, home = _project(tmp_path)
    _write_skill(root / ".claude" / "skills" / "my-own-skill")
    env = _env(home)
    env["OPENCODE_DISABLE_CLAUDE_CODE_SKILLS"] = value
    assert _sweep_ids(readiness.readiness_checks(root, provider_name=PROVIDER, env=env)) == [
        "opencode_coexistence_claude_user_skills"
    ]


def test_a_case_mismatched_flag_never_silences_the_blocking_row(
    tmp_path: Path,
) -> None:
    """The row this program treats as inescapable-without-action must not become
    escapable by a spelling nobody would notice is wrong."""
    root, home = _project(tmp_path)
    _write_skill(root / ".claude" / "skills" / "openphysics-git")
    env = _env(home)
    env["OPENCODE_DISABLE_CLAUDE_CODE_SKILLS"] = "TRUE"
    rows = readiness.readiness_checks(root, provider_name=PROVIDER, env=env)
    assert "opencode_coexistence_skill_collision" in _sweep_ids(rows)


@pytest.mark.parametrize(
    "flag", ["OPENCODE_DISABLE_CLAUDE_CODE_PROMPT", "OPENCODE_DISABLE_CLAUDE_CODE"]
)
def test_the_prompt_kill_switch_clears_the_global_guidance_finding(
    tmp_path: Path, flag: str
) -> None:
    root, home = _project(tmp_path)
    (home / ".claude").mkdir(parents=True, exist_ok=True)
    (home / ".claude" / "CLAUDE.md").write_text("global rules\n", encoding="utf-8")
    assert "opencode_coexistence_global_claude_prompt" in _sweep_ids(_rows(root, home))

    env = _env(home)
    env[flag] = "1"
    assert "opencode_coexistence_global_claude_prompt" not in _sweep_ids(
        readiness.readiness_checks(root, provider_name=PROVIDER, env=env)
    )


# --- what retirement reports ------------------------------------------------


@_needs_mode_bits
def test_the_retire_message_reports_what_was_removed_and_what_was_not(
    tmp_path: Path,
) -> None:
    """Configure, which retires first, is the only remedy for the one blocking row; a message
    that reads as success while the collision persists is worse than a failure."""
    root, home = _project(tmp_path)
    ours = _write_skill(root / ".claude" / "skills" / "openphysics-git")
    agents = root / ".codex" / "agents"
    agents.mkdir(parents=True)
    stuck = agents / "openphysics-analyst.toml"
    stuck.write_text('name = "openphysics-analyst"\n', encoding="utf-8")
    agents.chmod(0o555)  # listable, not writable: the unlink fails
    try:
        result = _retire.retire_previous_harness(root, incoming=_retire.OPENCODE_1)
    finally:
        agents.chmod(0o755)

    assert not ours.exists()
    assert stuck.is_file()
    assert result.metadata["artifacts"] == [
        ".claude/skills/openphysics-git (SKILL.md frontmatter name: openphysics-git)"
    ]
    assert result.metadata["failed"] and "openphysics-analyst.toml" in result.metadata["failed"][0]
    assert "Retired 1 OpenPhysics artifact" in result.message
    assert "Could not be removed" in result.message
    assert "openphysics-analyst.toml" not in result.message.split("Could not be removed")[0]


# --- a locked skill directory is unverified, not absent ---------------------


@_needs_mode_bits
def test_a_locked_native_skill_is_reported_rather_than_uncounted(
    tmp_path: Path,
) -> None:
    """"1 skill, ready" is a false statement about a tree holding two, one of
    which nobody could look inside."""
    root, home = _project(tmp_path)
    locked = _write_skill(root / ".opencode" / "skill" / "openphysics-locked")
    locked.chmod(0o000)
    try:
        rows = _rows(root, home)
    finally:
        locked.chmod(0o755)
    row = _row(rows, "opencode_skills")
    assert row.status == "unknown"
    assert "openphysics-locked" in row.message
    assert str(locked) in _row(rows, "opencode_unreadable_paths").message


@_needs_mode_bits
@pytest.mark.parametrize("tree", ["project", "home"])
def test_a_locked_colliding_copy_still_blocks(tmp_path: Path, tree: str) -> None:
    """A name is all the race needs. Dropping a copy that could not be read
    would delete the hazard from the picture rather than report it."""
    root, home = _project(tmp_path)
    base = root / ".claude" / "skills" if tree == "project" else home / ".claude" / "skills"
    locked = _write_skill(base / "openphysics-git")  # collides with the native copy
    locked.chmod(0o000)
    try:
        rows = _rows(root, home)
    finally:
        locked.chmod(0o755)

    row = _row(rows, "opencode_coexistence_skill_collision")
    assert row.status == "blocking"
    assert "openphysics-git" in row.message
    assert "could not be read" in row.message
    assert str(locked) in _row(rows, "opencode_unreadable_paths").message


@_needs_mode_bits
def test_a_locked_non_colliding_copy_is_still_swept(tmp_path: Path) -> None:
    """The stale-compose row reads the same scan, so an unverifiable name is
    reported there too rather than vanishing."""
    root, home = _project(tmp_path)
    locked = _write_skill(root / ".claude" / "skills" / "openphysics-retired")
    locked.chmod(0o000)
    try:
        rows = _rows(root, home)
    finally:
        locked.chmod(0o755)
    assert "openphysics-retired" in _row(
        rows, "opencode_coexistence_claude_openphysics_skills"
    ).message


# --- a workspace root reached through a link ---------------------------------


@pytest.mark.skipif(os.name != "posix", reason="symlink semantics are POSIX here")
def test_a_symlinked_workspace_root_retires_its_own_artifacts(
    tmp_path: Path,
) -> None:
    """A checkout reached through a symlink is the caller's path, and its
    artifacts are taken as through the real one."""
    root, home = _project(tmp_path)
    ours = _write_skill(root / ".claude" / "skills" / "openphysics-git")
    linked_root = tmp_path / "linked-project"
    linked_root.symlink_to(root)

    found = _retire.retirable_artifacts(linked_root, incoming=_retire.OPENCODE_1)
    assert any("openphysics-git" in artifact.describe(linked_root) for artifact in found)

    _retire.retire_previous_harness(linked_root, incoming=_retire.OPENCODE_1)
    assert not ours.exists()


@pytest.mark.skipif(os.name != "posix", reason="symlink semantics are POSIX here")
def test_a_symlink_loop_above_the_project_raises_nothing(tmp_path: Path) -> None:
    left = tmp_path / "left"
    right = tmp_path / "right"
    left.symlink_to(right)
    right.symlink_to(left)
    result = _retire.retire_previous_harness(left / "project", incoming=_retire.OPENCODE_1)
    assert result.metadata["artifacts"] == [] and result.metadata["failed"] == []


# --- the plugin entry's two shapes ------------------------------------------

_SPEC = "file:///install/openphysics/hooks/_shim/opencode/plugin.ts"
#: OpenCode's `plugin` array takes a bare spec or a `[spec, options]` pair; the
#: options half says how the shim is run, not which shim it is.
_PAIR = [_SPEC, {"command": ["/usr/bin/python", "-m", "openphysics.hooks"]}]


@pytest.mark.parametrize("declared", [_SPEC, _PAIR, tuple(_PAIR)], ids=["str", "pair", "tuple"])
@pytest.mark.parametrize(
    "configured", [[_SPEC], [_PAIR], _SPEC], ids=["str", "pair", "bare"]
)
def test_a_plugin_registration_matches_on_the_spec_whatever_shape_each_side_uses(
    declared: object, configured: object
) -> None:
    """Both sides reduce to the spec before they are compared, so a registration
    written in either form is the same registration read in either form."""
    assert _plugin_entry_present({"plugin": configured}, declared) is True


@pytest.mark.parametrize("declared", [_SPEC, _PAIR], ids=["str", "pair"])
def test_a_different_spec_is_not_the_registration(declared: object) -> None:
    other = "file:///elsewhere/openphysics/hooks/_shim/opencode/plugin.ts"
    assert _plugin_entry_present({"plugin": [other]}, declared) is False
    assert _plugin_entry_present({"plugin": [[other, {}]]}, declared) is False


@pytest.mark.parametrize("declared", [{"spec": _SPEC}, [], [{}], None, 7])
def test_an_entry_that_names_no_spec_registers_nothing(declared: object) -> None:
    assert _plugin_entry_present({"plugin": [_SPEC]}, declared) is False


def test_the_plugin_row_reads_a_pair_shaped_registration(
    tmp_path: Path, monkeypatch
) -> None:
    """The end-to-end path: the config carries the pair form, the hooks module
    declares the pair form, and the row reads it without falling through to the
    registration check."""
    from openphysics.providers.opencode import hooks_settings

    root, home = _project(tmp_path)
    shim = tmp_path / "plugin.ts"
    shim.write_text("// shim\n", encoding="utf-8")
    pair = [shim.as_uri(), {"python": str(shim)}]
    monkeypatch.setattr(hooks_settings, "packaged_shim_path", lambda: shim)
    monkeypatch.setattr(hooks_settings, "plugin_spec", lambda path=None: pair)
    monkeypatch.setattr(hooks_settings, "plugin_registered", lambda _root: False)
    _write_config(root, plugin=[pair])

    row = _row(_rows(root, home), "opencode_plugin")
    assert row.status == "ready"
    assert str(shim) in row.message


# --- a path that leads nowhere is absent -------------------------------------

_needs_symlinks = pytest.mark.skipif(
    os.name != "posix", reason="symlink semantics are POSIX here"
)


def _loop(first: Path, second: Path) -> None:
    """Two symlinks pointing at each other: a stat through either raises ELOOP,
    and nothing can be reached through them, as through a dangling link."""
    first.parent.mkdir(parents=True, exist_ok=True)
    first.symlink_to(second.name)
    second.symlink_to(first.name)


@_needs_symlinks
@pytest.mark.parametrize("tree", ["project", "home"])
def test_a_looping_skill_marker_is_no_copy_and_says_nothing(tmp_path: Path, tree: str) -> None:
    """`SKILL.md -> SKILL.md.loop -> SKILL.md` gives no process a file to read,
    so no skill name: there is no copy to collide, as for a dangling link."""
    root, home = _project(tmp_path)
    base = root / ".claude" / "skills" if tree == "project" else home / ".claude" / "skills"
    colliding = base / "openphysics-git"  # the native tree carries this name
    colliding.mkdir(parents=True)
    _loop(colliding / "SKILL.md", colliding / "SKILL.md.loop")

    rows = _rows(root, home)
    ids = {row.id for row in rows}
    assert "opencode_coexistence_skill_collision" not in ids
    assert "opencode_unreadable_paths" not in ids
    assert _sweep_ids(rows) == []


@_needs_symlinks
@pytest.mark.parametrize("tree", ["project", "home"])
def test_a_looping_skill_directory_entry_is_no_copy_and_says_nothing(
    tmp_path: Path, tree: str
) -> None:
    """The loop as the entry itself: no directory a scan can enter, and no
    copy, as for a dangling link."""
    root, home = _project(tmp_path)
    base = root / ".claude" / "skills" if tree == "project" else home / ".claude" / "skills"
    _loop(base / "openphysics-git", base / "openphysics-git-partner")

    rows = _rows(root, home)
    ids = {row.id for row in rows}
    assert "opencode_coexistence_skill_collision" not in ids
    assert "opencode_unreadable_paths" not in ids
    assert _sweep_ids(rows) == []


@_needs_symlinks
def test_a_looping_native_skill_is_not_counted(tmp_path: Path) -> None:
    """The skills row over a looping entry is the row of the same project
    without it."""
    root, home = _project(tmp_path)
    looped = root / ".opencode" / "skill" / "openphysics-looped"
    partner = root / ".opencode" / "skill" / "openphysics-looped-partner"
    _loop(looped, partner)
    row = _row(_rows(root, home), "opencode_skills")
    looped.unlink()
    partner.unlink()
    twin = _row(_rows(root, home), "opencode_skills")
    assert (row.status, row.message) == (twin.status, twin.message)
    assert "openphysics-looped" not in row.message


@_needs_symlinks
def test_a_broken_symlink_is_absent_and_says_nothing(tmp_path: Path) -> None:
    """ENOENT, ENOTDIR and ELOOP mean nothing is there. A dangling link is one
    of them, and a row about it would be a row about nothing."""
    root, home = _project(tmp_path)
    (root / ".claude" / "skills").mkdir(parents=True)
    (root / ".claude" / "skills" / "openphysics-git").symlink_to("nowhere")

    rows = _rows(root, home)
    assert _sweep_ids(rows) == []
    assert "opencode_unreadable_paths" not in {row.id for row in rows}


@_needs_symlinks
def test_retirement_leaves_a_looping_skill_directory_alone(tmp_path: Path) -> None:
    """Nothing is there to verify as ours: a looping entry is no directory, so
    the action takes nothing, and the link is left."""
    root, home = _project(tmp_path)
    _loop(
        root / ".claude" / "skills" / "openphysics-git",
        root / ".claude" / "skills" / "openphysics-git-partner",
    )
    result = _retire.retire_previous_harness(root, incoming=_retire.OPENCODE_1)
    assert result.metadata["artifacts"] == []
    assert (root / ".claude" / "skills" / "openphysics-git").is_symlink()


@_needs_symlinks
@pytest.mark.parametrize(
    ("kind", "expected"),
    [("loop", "absent"), ("dangling", "absent"), ("regular", "file")],
)
def test_the_probe_grades_the_errno(tmp_path: Path, kind: str, expected: str) -> None:
    target = tmp_path / "target"
    if kind == "loop":
        _loop(target, tmp_path / "partner")
    elif kind == "dangling":
        target.symlink_to("nowhere")
    else:
        target.write_text("x", encoding="utf-8")
    seen: set[Path] = set()
    assert readiness._harness_files.kind(target, unreadable=seen).kind == expected
    assert (target in seen) is (expected == "unreadable")


def test_the_configure_action_reports_a_config_it_cannot_merge_into(
    tmp_path: Path,
) -> None:
    """A wrong-shaped owned key makes the writer refuse; the setup action says
    so rather than raising, and the file is left byte-identical."""
    import json

    root, _home = _project(tmp_path)
    config_path = root / ".opencode" / "opencode.json"
    config_path.parent.mkdir(parents=True, exist_ok=True)
    original = json.dumps({"instructions": 42}, indent=2) + "\n"
    config_path.write_text(original, encoding="utf-8")

    result = readiness.run_setup_action(
        readiness.CONFIGURE_ACTION_ID, root, provider_name=PROVIDER
    )

    assert result.changed_files == []
    assert result.metadata["event"] == "config_owned_key_shape"
    assert "left untouched" in result.message
    assert config_path.read_text(encoding="utf-8") == original


def test_a_lookalike_shim_path_is_nobody_s_stale_entry(tmp_path: Path) -> None:
    """The stale-entry match starts at a path segment: a user's own
    ``my_shim/opencode/plugin.ts`` is not a moved OpenPhysics shim."""
    root, home = _project(tmp_path)
    _write_config(root, plugin=["file:///home/u/my_shim/opencode/plugin.ts"])
    row = _row(_rows(root, home), "opencode_plugin")
    assert row.status == "blocking"
    assert row.message.startswith(
        ".opencode/opencode.json has no OpenPhysics plugin entry that OpenCode 1 "
        "would load."
    )


def test_a_removal_string_in_the_plugin_array_changes_nothing(tmp_path: Path) -> None:
    """The ``plugins`` removal rule is OpenCode 2's: on OpenCode 1 a ``-<id>``
    string beside our entry leaves the row ready, and alone it is no entry."""
    from openphysics.providers.opencode import hooks_settings

    root, home = _project(tmp_path)
    _write_config(root, plugin=[_plugin_spec(), "-openphysics"])
    row = _row(_rows(root, home), "opencode_plugin")
    assert row.status == "ready"
    assert row.message == (
        "The OpenPhysics plugin is registered for OpenCode 1 and resolves to "
        f"{hooks_settings.packaged_shim_path()}. The interpreter resolves "
        "correctly. No further approval required."
    )
    _write_config(root, plugin=["-openphysics"])
    row = _row(_rows(root, home), "opencode_plugin")
    assert row.message.startswith(
        ".opencode/opencode.json has no OpenPhysics plugin entry that OpenCode 1 "
        "would load."
    )
    assert row.setup_action_id == "opencode.configure"


# --- the general strings, and the mismatch and mixed states -----------------


def _write_v2_config(root: Path, **overrides: object) -> Path:
    """A config in the OpenCode 2 form, as an OpenCode 2 compose writes it."""
    from openphysics.providers.opencode.v2 import config as v2_config
    from openphysics.providers.opencode.v2 import hooks_settings as v2_hooks

    config: dict[str, object] = {
        "mcp": {
            "servers": {
                v2_config.MCP_SERVER_KEY: v2_config.openphysics_mcp_entry(
                    command=["python", "-m", "openphysics.mcp.server"]
                )
            }
        },
        "plugins": [v2_hooks.plugin_spec()],
    }
    config.update(overrides)
    path = opencode_config.project_opencode_config_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")
    return path


_PROBED_1_REST = (
    " this project is configured in the OpenCode 2 form: OpenCode 1 loads no "
    "OpenPhysics plugin, so subagent work is not attributed, and it reads the "
    "tool connection without the OpenPhysics timeout, so a tool call that runs "
    "longer than 60 seconds is cut off."
)


def test_the_mismatch_message_names_the_cut_off_call() -> None:
    """OpenCode 1 reads an entry in the OpenCode 2 form without its ``timeout``
    object, so a call falls to the MCP SDK's 60 s per-call bound."""
    assert readiness._MISMATCH == "{prefix}" + _PROBED_1_REST
_CONFIGURE_REMEDY = (
    "Run 'Configure OpenCode for this project' (an OpenCode upgrade recomposes "
    "by itself), then start a new OpenCode session."
)
_NO_BINARY_REMEDY = (
    "Install OpenCode, or set OPENPHYSICS_OPENCODE_PATH to the binary you run."
)


def test_the_version_row_names_the_forms_written(tmp_path: Path, monkeypatch) -> None:
    root, home = _project(tmp_path)
    binary = tmp_path / "opencode"
    binary.write_text("#!/bin/sh\n")
    monkeypatch.setattr(
        readiness,
        "_run_opencode",
        lambda _exe, args: "1.19.5" if tuple(args) == ("--version",) else None,
    )
    row = _row(_rows(root, home, executable=binary), "opencode_binary")
    assert row.status == "ready"
    assert row.message == (
        f"OpenCode 1.19.5 at {binary}; OpenPhysics writes the configuration, "
        "plugin and skill forms for OpenCode 1."
    )


def test_an_unknown_version_names_the_forms_written(tmp_path: Path, monkeypatch) -> None:
    root, home = _project(tmp_path)
    binary = tmp_path / "opencode"
    binary.write_text("#!/bin/sh\n")
    monkeypatch.setattr(readiness, "_run_opencode", lambda _exe, args: None)
    row = _row(_rows(root, home, executable=binary), "opencode_binary")
    assert row.status == "unknown"
    assert row.message == (
        f"{binary} did not report a version, so it cannot be verified whether it "
        "meets the 1.18.26 requirement; the OpenCode 1 forms are written."
    )


def test_no_binary_names_the_forms_written(tmp_path: Path) -> None:
    root, home = _project(tmp_path)
    row = _row(_rows(root, home), "opencode_binary")
    assert row.message.endswith(
        "Composed artifacts are still written, in the OpenCode 1 forms."
    )


def test_the_plugin_row_names_the_major_it_is_registered_for(tmp_path: Path) -> None:
    from openphysics.providers.opencode import hooks_settings

    root, home = _project(tmp_path)
    row = _row(_rows(root, home), "opencode_plugin")
    assert row.status == "ready"
    assert row.message == (
        "The OpenPhysics plugin is registered for OpenCode 1 and resolves to "
        f"{hooks_settings.packaged_shim_path()}. The interpreter resolves "
        "correctly. No further approval required."
    )


def test_without_a_verified_version_the_no_entry_cause_names_no_major(
    tmp_path: Path,
) -> None:
    from openphysics.providers.opencode import probe

    probe.reset_version_memo()
    probe.seed_version_memo(None, None, evidence="database", major=1)
    root, home = _project(tmp_path)
    _write_config(root, plugin=["their-plugin"])
    row = _row(_rows(root, home), "opencode_plugin")
    assert row.message.startswith(
        ".opencode/opencode.json has no OpenPhysics plugin entry that OpenCode "
        "would load."
    )


def test_a_file_in_the_opencode_2_form_is_the_version_row_s_mismatch(
    tmp_path: Path, monkeypatch
) -> None:
    root, home = _project(tmp_path)
    _write_v2_config(root)
    binary = tmp_path / "opencode"
    binary.write_text("#!/bin/sh\n")
    monkeypatch.setattr(
        readiness,
        "_run_opencode",
        lambda _exe, args: "1.19.5" if tuple(args) == ("--version",) else None,
    )
    rows = _rows(root, home, executable=binary)
    row = _row(rows, "opencode_binary")
    assert row.status == "warning"
    assert row.label == "OpenCode CLI"
    assert row.message == "OpenCode 1.19.5 is installed, but" + _PROBED_1_REST
    assert row.remedy == _CONFIGURE_REMEDY
    assert row.setup_action_id == "opencode.configure"


@pytest.mark.parametrize(
    ("binary_found", "evidence", "prefix"),
    [
        (
            True,
            "database",
            "{executable} did not report a version; its session database is "
            "OpenCode 1's, and",
        ),
        (
            False,
            "database",
            "No opencode binary was found; the session database is OpenCode 1's, and",
        ),
        (
            False,
            "banner",
            "No opencode binary was found now; the one last seen was OpenCode "
            "1.19.5, and",
        ),
    ],
    ids=["binary-database", "no-binary-database", "no-binary-remembered-banner"],
)
def test_the_mismatch_prefix_says_what_the_major_rests_on(
    tmp_path: Path, monkeypatch, binary_found: bool, evidence: str, prefix: str
) -> None:
    """With a binary and a banner the prefix is the version's (above); without a
    banner it is the session database's verdict, with or without a binary; with
    no binary and a remembered banner it is the remembered version. With no
    binary the remedy is the no-binary row's and the row offers no action."""
    from openphysics.providers.opencode import probe

    root, home = _project(tmp_path)
    _write_v2_config(root)
    binary = tmp_path / "opencode"
    binary.write_text("#!/bin/sh\n")
    monkeypatch.setattr(readiness, "_run_opencode", lambda _exe, args: None)
    probe.reset_version_memo()
    if evidence == "banner":
        # The banner an earlier resolution read, for a binary no longer found.
        probe.seed_version_memo(tmp_path / "gone" / "opencode", (1, 19, 5), evidence="banner")
    else:
        probe.seed_version_memo(None, None, evidence="database", major=1)
    rows = _rows(root, home, **({"executable": binary} if binary_found else {}))
    row = _row(rows, "opencode_binary")
    assert row.status == "warning"
    assert row.message == prefix.format(executable=binary) + _PROBED_1_REST
    if binary_found:
        assert row.remedy == _CONFIGURE_REMEDY
        assert row.setup_action_id == "opencode.configure"
    else:
        assert row.remedy == _NO_BINARY_REMEDY
        assert row.setup_action_id is None


def test_a_file_in_the_other_form_omits_the_configuration_and_plugin_rows(
    tmp_path: Path,
) -> None:
    root, home = _project(tmp_path)
    _write_v2_config(root)
    ids = [row.id for row in _rows(root, home)]
    assert "opencode_config" not in ids
    assert "opencode_plugin" not in ids
    assert ids.count("opencode_binary") == 1
    assert _row(_rows(root, home), "opencode_binary").status == "warning"


def test_a_jsonc_file_in_the_other_form_omits_its_rows_as_a_plain_one_does(
    tmp_path: Path,
) -> None:
    """The writer edits a JSONC file into this major's form, so the omission
    rule holds for it as for plain JSON."""
    root, home = _project(tmp_path)
    path = _write_v2_config(root)
    path.write_text("// mine\n" + path.read_text(encoding="utf-8"), encoding="utf-8")
    ids = [row.id for row in _rows(root, home)]
    assert "opencode_config" not in ids
    assert "opencode_plugin" not in ids
    assert _row(_rows(root, home), "opencode_binary").remedy == _NO_BINARY_REMEDY


def test_a_jsonc_file_in_the_other_form_the_writer_cannot_rewrite_keeps_its_rows(
    tmp_path: Path, monkeypatch
) -> None:
    """The configuration row and the version row both carry the approved remedy
    with the hand edits; with no binary found the version row's remedy is the
    no-binary row's."""
    root, home = _project(tmp_path)
    config = _refuse_edits(_write_v2_config(root))
    binary = tmp_path / "opencode"
    binary.write_text("#!/bin/sh\n")
    monkeypatch.setattr(
        readiness,
        "_run_opencode",
        lambda _exe, args: "1.19.5" if tuple(args) == ("--version",) else None,
    )
    rows = _rows(root, home, executable=binary)
    assert _row(rows, "opencode_config").status == "blocking"
    assert _row(rows, "opencode_config").remedy == _hand_edit_remedy(root, config)
    assert _row(rows, "opencode_plugin").status == "blocking"
    assert _row(rows, "opencode_binary").remedy == _hand_edit_remedy(root, config)
    assert "Remove the OpenPhysics entries of the other OpenCode form" in (
        _row(rows, "opencode_binary").remedy or ""
    )
    rows = _rows(root, home)
    assert _row(rows, "opencode_binary").remedy == _NO_BINARY_REMEDY
    assert _row(rows, "opencode_config").status == "blocking"


def test_no_mismatch_for_a_file_in_neither_form(tmp_path: Path) -> None:
    root, home = _project(tmp_path)
    _write_config(root, mcp={}, plugin=[])
    rows = _rows(root, home)
    assert "configured in" not in _row(rows, "opencode_binary").message
    assert _row(rows, "opencode_config").status == "blocking"


def test_a_file_in_both_forms_is_the_configuration_row_s_mixed_file(
    tmp_path: Path,
) -> None:
    from openphysics.providers.opencode.v2 import config as v2_config
    from openphysics.providers.opencode.v2 import hooks_settings as v2_hooks

    root, home = _project(tmp_path)
    v1_mcp = opencode_config.openphysics_mcp_entry(
        command=["python", "-m", "openphysics.mcp.server"]
    )
    v2_mcp = v2_config.openphysics_mcp_entry(
        command=["python", "-m", "openphysics.mcp.server"]
    )
    path = _write_config(
        root,
        mcp={opencode_config.MCP_SERVER_KEY: v1_mcp, "servers": {"openphysics": v2_mcp}},
        plugins=[v2_hooks.plugin_spec()],
    )
    rows = _rows(root, home)
    row = _row(rows, "opencode_config")
    assert row.status == "warning"
    assert row.message == (
        f"{path} carries the OpenPhysics entries in both the OpenCode 1 and the "
        "OpenCode 2 form; OpenCode 2 prefers its own form and warns about the "
        "other, and OpenCode 1 reads the OpenCode 2 keys through its "
        "compatibility layer, warning about the ones it cannot represent."
    )
    assert row.remedy == (
        "Run 'Configure OpenCode for this project', which keeps the installed "
        "OpenCode's form and removes the other."
    )
    assert row.setup_action_id == "opencode.configure"
    # No mismatch for a mixed file: the configuration row reports it.
    assert "configured in" not in _row(rows, "opencode_binary").message
    assert _row(rows, "opencode_plugin").status == "ready"


def test_a_mixed_file_missing_this_major_s_keys_blocks(tmp_path: Path) -> None:
    from openphysics.providers.opencode.v2 import hooks_settings as v2_hooks

    root, home = _project(tmp_path)
    _write_config(root, plugin=[], plugins=[v2_hooks.plugin_spec()])
    row = _row(_rows(root, home), "opencode_config")
    assert row.status == "blocking"
    assert "in both the OpenCode 1 and the OpenCode 2 form" in row.message


# --- a guidance file that is not UTF-8 --------------------------------------


_LATIN_1 = "café notes ÿ\n".encode("latin-1")


def _undecodable(name: str) -> str:
    return (
        f"{name} cannot be read as UTF-8, so whether it holds the OpenPhysics "
        "guidance block cannot be told; the next compose leaves it untouched."
    )


def test_a_latin_1_agents_md_costs_the_root_guidance_row_alone(tmp_path: Path) -> None:
    """A guidance file that does not decode is a root guidance row of its own,
    unknown and with no action; every other row stands."""
    root, home = _project(tmp_path)
    clean = [row.id for row in _rows(root, home)]
    (root / "AGENTS.md").write_bytes(
        _LATIN_1 + render_managed_guidance("", "# guidance").encode("utf-8")
    )
    rows = _rows(root, home)
    assert [row.id for row in rows] == clean
    row = _row(rows, "opencode_root_guidance")
    assert row.status == "unknown"
    assert row.message == _undecodable("AGENTS.md")
    assert row.remedy is None
    assert row.setup_action_id is None


def test_a_latin_1_claude_md_target_costs_the_root_guidance_row_alone(
    tmp_path: Path,
) -> None:
    root, home = _project(tmp_path)
    (root / "AGENTS.md").unlink()
    clean = [row.id for row in _rows(root, home)]
    (root / "CLAUDE.md").write_bytes(
        _LATIN_1 + render_managed_guidance("", "# guidance").encode("utf-8")
    )
    rows = _rows(root, home)
    assert [row.id for row in rows] == clean
    row = _row(rows, "opencode_root_guidance")
    assert row.status == "unknown"
    assert row.message == _undecodable("CLAUDE.md")


@pytest.mark.skipif(
    os.name != "posix" or os.geteuid() == 0,
    reason="permission bits do not restrict this user",
)
def test_an_unreadable_guidance_file_reads_as_one_the_compose_cannot_write(tmp_path: Path) -> None:
    """A guidance file that cannot be read at all is one the compose cannot
    write: the not-installed row names it and the reason; only one that reads
    and does not decode has a row of its own."""
    root, home = _project(tmp_path)
    target = root / "AGENTS.md"
    target.chmod(0o000)
    try:
        row = _row(_rows(root, home), "opencode_root_guidance")
    finally:
        target.chmod(0o644)
    assert row.status == "warning"
    assert row.message == (
        f"OpenPhysics root guidance is not installed in {target}, and the file "
        f"cannot be written ({os.strerror(13)})."
    )


def test_a_latin_1_claude_md_beside_agents_md_costs_the_sweep_alone(
    tmp_path: Path,
) -> None:
    root, home = _project(tmp_path)
    (root / "CLAUDE.md").write_bytes(_LATIN_1)
    rows = _rows(root, home)
    assert _sweep_ids(rows) == []
    assert _row(rows, "opencode_root_guidance").status == "ready"


def test_an_unexpandable_executable_override_is_no_binary(tmp_path: Path) -> None:
    """An ``OPENPHYSICS_OPENCODE_PATH`` naming an unknown user's home names no
    file; the pass reads it as no binary, as the version memo does, and the
    binary row names the variable."""
    root, home = _project(tmp_path)
    env = {**_env(home), "OPENPHYSICS_OPENCODE_PATH": "~nosuchuser-o3c-1/opencode"}
    rows = readiness.readiness_checks(root, provider_name=PROVIDER, env=env)
    row = _row(rows, "opencode_binary")
    assert row.status == "warning"
    assert row.message == (
        "OPENPHYSICS_OPENCODE_PATH is set to ~nosuchuser-o3c-1/opencode, which is not an "
        "OpenCode binary OpenPhysics can run, so its version, the session database "
        "it opens, and the plugin it loads cannot be confirmed. Composed artifacts "
        "are still written, in the OpenCode 1 forms."
    )
    assert row.remedy == (
        "Point OPENPHYSICS_OPENCODE_PATH at the binary you run, or unset it to use "
        "the one on PATH."
    )


# --- the form state: a partial or unwritable other form ----------------------


def _v2_mcp_only(root: Path, **overrides: object) -> Path:
    from openphysics.providers.opencode.v2 import config as v2_config

    config: dict[str, object] = {
        "mcp": {
            "servers": {
                v2_config.MCP_SERVER_KEY: v2_config.openphysics_mcp_entry(
                    command=["python", "-m", "openphysics.mcp.server"]
                )
            }
        }
    }
    config.update(overrides)
    path = opencode_config.project_opencode_config_path(root)
    path.write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")
    return path


def test_a_plugin_only_other_form_is_no_mismatch(tmp_path: Path) -> None:
    """One of the other major's entries is not its complete form: the ordinary
    rows stand and name what is missing."""
    from openphysics.providers.opencode.v2 import hooks_settings as v2_hooks

    root, home = _project(tmp_path)
    path = opencode_config.project_opencode_config_path(root)
    path.write_text(json.dumps({"plugins": [v2_hooks.plugin_spec()]}), encoding="utf-8")
    rows = _rows(root, home)
    assert "configured in" not in _row(rows, "opencode_binary").message
    row = _row(rows, "opencode_config")
    assert row.status == "blocking"
    assert row.message.startswith(
        f"{path} does not carry mcp.openphysics and a plugin entry."
    )
    assert _row(rows, "opencode_plugin").status == "blocking"


def test_an_mcp_only_other_form_is_no_mismatch(tmp_path: Path) -> None:
    root, home = _project(tmp_path)
    path = _v2_mcp_only(root)
    rows = _rows(root, home)
    assert "configured in" not in _row(rows, "opencode_binary").message
    assert _row(rows, "opencode_config").message.startswith(
        f"{path} does not carry mcp.openphysics and a plugin entry."
    )
    assert _row(rows, "opencode_plugin").status == "blocking"


def test_an_unwritable_partial_other_form_keeps_its_blocking_rows(
    tmp_path: Path,
) -> None:
    """``plugin: 3`` is a shape the OpenCode 1 merge refuses."""
    root, home = _project(tmp_path)
    _v2_mcp_only(root, plugin=3)
    rows = _rows(root, home)
    assert "configured in" not in _row(rows, "opencode_binary").message
    assert _row(rows, "opencode_config").status == "blocking"
    assert _row(rows, "opencode_plugin").status == "blocking"


def test_an_unwritable_complete_other_form_keeps_its_blocking_rows(
    tmp_path: Path,
) -> None:
    """The mismatch state reports the complete other form; Configure cannot
    rewrite a file the merge refuses, so the configuration and plugin rows
    stay."""
    root, home = _project(tmp_path)
    _write_v2_config(root, plugin=3)
    rows = _rows(root, home)
    assert _row(rows, "opencode_binary").message.endswith(_PROBED_1_REST)
    assert _row(rows, "opencode_config").status == "blocking"
    assert _row(rows, "opencode_plugin").status == "blocking"


# --- the review pins: precedence, default prefixes, the mixed file's JSONC ---


def test_the_mismatch_state_takes_precedence_over_the_below_floor_warning(
    tmp_path: Path, monkeypatch
) -> None:
    """Below the floor with a file in the other form, the version row is the
    mismatch, since the configuration and plugin rows are left out; the floor
    warning returns once the file is in this major's form."""
    root, home = _project(tmp_path)
    binary = tmp_path / "opencode"
    binary.write_text("#!/bin/sh\n")
    monkeypatch.setattr(
        readiness,
        "_run_opencode",
        lambda _exe, args: "1.10.0" if tuple(args) == ("--version",) else None,
    )
    _write_v2_config(root)
    row = _row(_rows(root, home, executable=binary), "opencode_binary")
    assert row.status == "warning"
    assert row.message == "OpenCode 1.10.0 is installed, but" + _PROBED_1_REST

    _write_config(root)
    row = _row(_rows(root, home, executable=binary), "opencode_binary")
    assert row.status == "warning"
    assert row.message.startswith("OpenCode 1.10.0 is below the 1.18.26")


@pytest.mark.parametrize(
    ("binary_found", "prefix"),
    [
        (
            True,
            "{executable} did not report a version and its session database says "
            "nothing; OpenPhysics assumes OpenCode 2, and",
        ),
        (
            False,
            "No opencode binary was found and the session database says nothing; "
            "OpenPhysics assumes OpenCode 2, and",
        ),
    ],
    ids=["binary-default", "no-binary-default"],
)
def test_the_default_evidence_mismatch_prefixes(
    tmp_path: Path, monkeypatch, binary_found: bool, prefix: str
) -> None:
    from openphysics.providers.opencode import probe

    root, home = _project(tmp_path)
    _write_v2_config(root)
    binary = tmp_path / "opencode"
    binary.write_text("#!/bin/sh\n")
    monkeypatch.setattr(readiness, "_run_opencode", lambda _exe, args: None)
    probe.reset_version_memo()
    probe.seed_version_memo(None, None, evidence="default", major=2)
    rows = _rows(root, home, **({"executable": binary} if binary_found else {}))
    row = _row(rows, "opencode_binary")
    assert row.status == "warning"
    assert row.message == prefix.format(executable=binary) + _PROBED_1_REST
    assert row.remedy == (_CONFIGURE_REMEDY if binary_found else _NO_BINARY_REMEDY)


def _mixed_jsonc(root: Path, *, complete: bool) -> dict:
    from openphysics.providers.opencode.v2 import hooks_settings as v2_hooks

    path = _write_config(
        root,
        plugins=[v2_hooks.plugin_spec()],
        **({} if complete else {"plugin": []}),
    )
    return _refuse_edits(path)


def test_a_mixed_jsonc_file_with_this_major_s_keys_names_the_hand_edits(
    tmp_path: Path,
) -> None:
    root, home = _project(tmp_path)
    config = _mixed_jsonc(root, complete=True)
    row = _row(_rows(root, home), "opencode_config")
    assert row.status == "warning"
    assert "in both the OpenCode 1 and the OpenCode 2 form" in row.message
    assert row.remedy == _hand_edit_remedy(root, config)


def test_a_mixed_jsonc_file_missing_this_major_s_keys_names_the_hand_edits(
    tmp_path: Path,
) -> None:
    root, home = _project(tmp_path)
    config = _mixed_jsonc(root, complete=False)
    row = _row(_rows(root, home), "opencode_config")
    assert row.status == "blocking"
    assert "in both the OpenCode 1 and the OpenCode 2 form" in row.message
    assert row.remedy == _hand_edit_remedy(root, config)


def test_a_mixed_jsonc_file_the_writer_can_edit_is_the_plain_file_s_row(
    tmp_path: Path,
) -> None:
    from openphysics.providers.opencode.v2 import hooks_settings as v2_hooks

    root, home = _project(tmp_path)
    path = _write_config(root, plugins=[v2_hooks.plugin_spec()])
    path.write_text("// mine\n" + path.read_text(encoding="utf-8"), encoding="utf-8")
    row = _row(_rows(root, home), "opencode_config")
    assert row.remedy == (
        "Run 'Configure OpenCode for this project', which keeps the installed "
        "OpenCode's form and removes the other."
    )


@pytest.mark.skipif(
    os.name != "posix" or (hasattr(os, "geteuid") and os.geteuid() == 0),
    reason="POSIX permissions",
)
def test_configure_over_a_read_only_file_answers_rather_than_raising(
    tmp_path: Path,
) -> None:
    root, _home = _project(tmp_path)
    path = _write_v2_config(root)
    before = path.read_bytes()
    path.chmod(0o444)
    try:
        result = readiness.run_setup_action(
            readiness.CONFIGURE_ACTION_ID, root, provider_name=PROVIDER
        )
    finally:
        path.chmod(0o644)
    # The dry run refuses a file the write may not land on: the hand-edit
    # refusal, as for a JSONC file, which is what the configuration row lists.
    assert result.message.startswith(
        "OpenCode configuration was left untouched: OpenPhysics could not update "
        f"its own entries in {path}, so the OpenPhysics keys were not written. "
        "Make these "
    )
    assert result.metadata["event"] == "config_jsonc_manual"
    assert path.read_bytes() == before


def test_configure_edits_a_jsonc_file_in_place(tmp_path: Path) -> None:
    root, _home = _project(tmp_path)
    path = opencode_config.project_opencode_config_path(root)
    path.write_text('{\n  // mine\n  "theme": "dark",\n}\n', encoding="utf-8")
    result = readiness.run_setup_action(
        readiness.CONFIGURE_ACTION_ID, root, provider_name=PROVIDER
    )
    assert path in result.changed_files
    assert path.read_text(encoding="utf-8").startswith('{\n  // mine\n  "theme": "dark",\n')
    mcp_entry, plugin_target = _intended(root)
    written = opencode_config.read_opencode_config(path)
    assert written["mcp"][opencode_config.MCP_SERVER_KEY] == mcp_entry
    assert written["plugin"] == [plugin_target]


def test_configure_over_a_jsonc_file_it_cannot_rewrite_reports_the_hand_edits(
    tmp_path: Path,
) -> None:
    root, _home = _project(tmp_path)
    path = opencode_config.project_opencode_config_path(root)
    config = _refuse_edits(path)
    before = path.read_bytes()
    result = readiness.run_setup_action(
        readiness.CONFIGURE_ACTION_ID, root, provider_name=PROVIDER
    )
    mcp_entry, plugin_target = _intended(root)
    assert result.message.startswith(
        "OpenCode configuration was left untouched: "
        + opencode_config.manual_edit_message(
            path,
            opencode_config.hand_edits(
                config, mcp_entry=mcp_entry, plugin_target=plugin_target
            ),
        )
    )
    assert result.metadata["event"] == "config_jsonc_manual"
    assert path.read_bytes() == before


@pytest.mark.parametrize("major", [1, 2])
def test_the_adapter_judges_the_file_against_the_entries_it_writes(
    tmp_path: Path, monkeypatch, major: int
) -> None:
    """The rows are computed over the MCP command and plugin spec the adapter's
    own writer uses, which the adapter passes in, on both majors."""
    from openphysics.providers.opencode.adapter import OpenCodeAdapter
    from openphysics.providers.opencode.v2.adapter import OpenCode2Adapter

    cls = OpenCodeAdapter if major == 1 else OpenCode2Adapter
    seen: dict = {}

    def capture(project_root, **kwargs):
        seen.update(kwargs)
        return []

    adapter = object.__new__(cls)
    cls.__init__(adapter, probe_database=False)
    monkeypatch.setattr(adapter._readiness, "readiness_checks", capture)
    monkeypatch.setattr(adapter, "_resolve_paths", lambda _root=None: None)
    adapter.readiness_checks(tmp_path)
    assert seen["mcp_entry"] == adapter._config.openphysics_mcp_entry(
        command=OpenCodeAdapter._mcp_server_command(tmp_path.resolve())
    )
    assert seen["plugin_target"] == adapter._hooks_settings.plugin_spec()
    assert ("codemode" in seen["mcp_entry"]) is (major == 2)


# --- the main persona's bare skill in the sweep ------------------------------------


def test_a_bare_openphysics_skill_in_both_trees_is_the_blocking_collision(
    tmp_path: Path,
) -> None:
    """The main persona composes to the bare ``openphysics`` directory in every
    harness, so a Claude Code compose's copy races the OpenCode one exactly as
    a namespaced skill does, and is not reported as the user's."""
    root, home = _project(tmp_path)
    _write_skill(root / ".opencode" / "skill" / "openphysics")
    _write_skill(root / ".claude" / "skills" / "openphysics")
    rows = _rows(root, home)
    row = _row(rows, "opencode_coexistence_skill_collision")
    assert row.status == "blocking"
    assert row.message.endswith(" for openphysics on successive runs.")
    assert "opencode_coexistence_claude_user_skills" not in _sweep_ids(rows)


def test_a_bare_openphysics_skill_left_by_claude_code_is_named_as_from_a_previous_compose(
    tmp_path: Path,
) -> None:
    root, home = _project(tmp_path)
    _write_skill(root / ".claude" / "skills" / "openphysics")
    _write_skill(root / ".claude" / "skills" / "openphysicsx")
    rows = _rows(root, home)
    row = _row(rows, "opencode_coexistence_claude_openphysics_skills")
    assert row.message.startswith(".claude/skills carries openphysics from an earlier")
    # The exact name only: a user skill that merely starts with it is theirs.
    user = _row(rows, "opencode_coexistence_claude_user_skills")
    assert user.message.startswith("OpenCode ingests .claude/skills (openphysicsx), ")


def test_a_bare_openphysics_skill_in_the_codex_tree_is_named_by_the_previous_harness_row(
    tmp_path: Path,
) -> None:
    root, home = _project(tmp_path)
    _write_skill(root / ".codex" / "skills" / "openphysics")
    row = _row(_rows(root, home), "opencode_coexistence_previous_harness")
    assert row.message == (
        "This workspace still carries OpenPhysics artifacts an earlier compose or "
        "configure wrote: .codex/skills."
    )


def test_a_bare_openphysics_skill_under_home_is_not_named_as_the_users(
    tmp_path: Path,
) -> None:
    """The home tree's copy of the main persona is ours by its exact name, as
    the project's is, so neither reaches the user-skills row."""
    root, home = _project(tmp_path)
    _write_skill(root / ".claude" / "skills" / "openphysics")
    _write_skill(home / ".claude" / "skills" / "openphysics")
    rows = _rows(root, home)
    row = _row(rows, "opencode_coexistence_claude_openphysics_skills")
    assert row.message.startswith(".claude/skills carries openphysics from an earlier")
    assert "opencode_coexistence_claude_user_skills" not in _sweep_ids(rows)
