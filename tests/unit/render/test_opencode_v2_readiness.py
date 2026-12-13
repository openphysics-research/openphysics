"""The OpenCode 2 readiness rows.

The row set is the OpenCode 1 assembly with the OpenCode 2 builders for the rows
whose subject differs: the version row (no floor; the forms written), the
configuration row over ``mcp.servers.openphysics`` and the ``plugins`` entry,
the plugin row over that entry and the plugin directory, the MCP call budget
over ``timeout.execution``, the JSONC sibling's ``plugins`` rule, and the
session database row over ``debug paths db``. Configure writes the OpenCode 2
form, retire first.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from openphysics.providers.opencode import probe
from openphysics.providers.opencode import readiness as v1_readiness
from openphysics.providers.opencode.config import rendered_major
from openphysics.providers.opencode.v2 import config as v2_config
from openphysics.providers.opencode.v2 import hooks_settings as v2_hooks
from openphysics.providers.opencode.v2 import readiness
from openphysics.providers.opencode_paths import (
    project_opencode_config_jsonc_path,
    project_opencode_config_path,
    resolve_opencode_paths,
)
from openphysics.providers.root_guidance import render_managed_guidance


pytestmark = pytest.mark.opencode_major(2)

PROVIDER = "opencode"


def _env(home: Path, *, executable: Path | None = None) -> dict[str, str]:
    env = {"HOME": str(home), "PATH": ""}
    if executable is not None:
        env["OPENPHYSICS_OPENCODE_PATH"] = str(executable)
    return env


def _write_config(root: Path, **overrides: object) -> Path:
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
    path = project_opencode_config_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")
    return path


def _project(tmp_path: Path) -> tuple[Path, Path]:
    root = tmp_path / "project"
    home = tmp_path / "home"
    (root / ".openphysics" / "generated" / "opencode").mkdir(parents=True)
    home.mkdir()
    (root / ".openphysics" / "generated" / "opencode" / "root_guidance.md").write_text(
        "# guidance\n", encoding="utf-8"
    )
    (root / "AGENTS.md").write_text(render_managed_guidance("", "# guidance"), encoding="utf-8")
    _write_config(root)
    return root, home


def _rows(root: Path, home: Path, **kwargs: object) -> list:
    return readiness.readiness_checks(
        root, provider_name=PROVIDER, env=_env(home, **kwargs)  # type: ignore[arg-type]
    )


def _row(rows: list, row_id: str):
    matches = [row for row in rows if row.id == row_id]
    assert len(matches) == 1, f"{row_id} appears {len(matches)} times in {[r.id for r in rows]}"
    return matches[0]


def _binary(tmp_path: Path) -> Path:
    binary = tmp_path / "opencode"
    binary.write_text("#!/bin/sh\n", encoding="utf-8")
    return binary


def _answers(monkeypatch, answers: dict[tuple[str, ...], str | None]) -> list[tuple[str, ...]]:
    calls: list[tuple[str, ...]] = []

    def run(_exe, args):
        calls.append(tuple(args))
        return answers.get(tuple(args))

    monkeypatch.setattr(v1_readiness, "_run_opencode", run)
    return calls


# --- the binary and its version ---------------------------------------------


def test_the_version_row_names_the_forms_written(tmp_path: Path, monkeypatch) -> None:
    root, home = _project(tmp_path)
    binary = _binary(tmp_path)
    _answers(monkeypatch, {("--version",): "opencode v2.1.2"})
    row = _row(_rows(root, home, executable=binary), "opencode_binary")
    assert row.status == "ready"
    assert row.message == (
        f"OpenCode 2.1.2 at {binary}; OpenPhysics writes the configuration, "
        "plugin and skill forms for OpenCode 2."
    )


def test_the_version_row_checks_no_floor(tmp_path: Path, monkeypatch) -> None:
    """The row names the class's major; an OpenCode 2 class's binary below the
    OpenCode 1 floor is reported ready, not graded against it."""
    root, home = _project(tmp_path)
    binary = _binary(tmp_path)
    _answers(monkeypatch, {("--version",): "1.18.25"})
    row = _row(_rows(root, home, executable=binary), "opencode_binary")
    assert row.status == "ready"
    assert "below" not in row.message


def test_the_snapshot_stamp_is_an_unknown_version(tmp_path: Path, monkeypatch) -> None:
    root, home = _project(tmp_path)
    binary = _binary(tmp_path)
    _answers(monkeypatch, {("--version",): "0.0.0-main-202601010000"})
    assert _row(_rows(root, home, executable=binary), "opencode_binary").status == "unknown"


def test_an_unknown_version_names_the_forms_written(tmp_path: Path, monkeypatch) -> None:
    root, home = _project(tmp_path)
    binary = _binary(tmp_path)
    _answers(monkeypatch, {("--version",): "garbage"})
    row = _row(_rows(root, home, executable=binary), "opencode_binary")
    assert row.status == "unknown"
    assert row.message == (
        f"{binary} did not report a version, so it cannot be verified whether it "
        "meets the 1.18.26 requirement; the OpenCode 2 forms are written."
    )


def test_no_binary_names_the_forms_written(tmp_path: Path) -> None:
    root, home = _project(tmp_path)
    row = _row(_rows(root, home), "opencode_binary")
    assert row.status == "warning"
    assert row.message.endswith(
        "Composed artifacts are still written, in the OpenCode 2 forms."
    )


def test_the_banner_readiness_read_is_handed_to_the_memo(
    tmp_path: Path, monkeypatch
) -> None:
    root, home = _project(tmp_path)
    binary = _binary(tmp_path)
    _answers(monkeypatch, {("--version",): "opencode v2.1.3"})
    _rows(root, home, executable=binary)
    entry = probe._memo[str(binary)]
    assert (entry.version, entry.evidence) == ((2, 1, 3), probe.EVIDENCE_BANNER)


# --- the configuration row ----------------------------------------------------


def test_the_configuration_row_is_ready_over_the_opencode_2_keys(tmp_path: Path) -> None:
    root, home = _project(tmp_path)
    assert _row(_rows(root, home), "opencode_config").status == "ready"


def test_the_configuration_row_names_the_missing_opencode_2_keys(tmp_path: Path) -> None:
    root, home = _project(tmp_path)
    _write_config(root, mcp={}, plugins=[])
    row = _row(_rows(root, home), "opencode_config")
    assert row.status == "blocking"
    assert "mcp.servers.openphysics and a plugins entry" in row.message
    assert row.setup_action_id == "opencode.configure"


# --- the plugin row -----------------------------------------------------------


def test_the_plugin_row_is_ready_over_the_opencode_2_entry(tmp_path: Path) -> None:
    root, home = _project(tmp_path)
    row = _row(_rows(root, home), "opencode_plugin")
    assert row.status == "ready"
    assert row.message == (
        "The OpenPhysics plugin is registered for OpenCode 2 and resolves to "
        f"{v2_hooks.packaged_plugin_dir()}. The interpreter resolves correctly. "
        "No further approval required."
    )


def test_an_opencode_1_entry_is_no_opencode_2_registration(tmp_path: Path) -> None:
    from openphysics.providers.opencode import hooks_settings as v1_hooks

    root, home = _project(tmp_path)
    _write_config(root, plugins=[], plugin=[v1_hooks.plugin_spec()])
    row = _row(_rows(root, home), "opencode_plugin")
    assert row.status == "blocking"
    assert row.message.startswith(
        ".opencode/opencode.json has no OpenPhysics plugin entry that OpenCode 2 "
        "would load."
    )


def test_without_a_verified_version_the_no_entry_cause_names_no_major(
    tmp_path: Path,
) -> None:
    probe.reset_version_memo()
    probe.seed_version_memo(None, None, major=2)
    root, home = _project(tmp_path)
    _write_config(root, plugins=["their-plugin"])
    row = _row(_rows(root, home), "opencode_plugin")
    assert row.message.startswith(
        ".opencode/opencode.json has no OpenPhysics plugin entry that OpenCode "
        "would load."
    )


def test_a_stale_opencode_2_entry_names_the_move(tmp_path: Path) -> None:
    root, home = _project(tmp_path)
    stale = "file:///opt/old/openphysics/hooks/_shim/opencode/v2"
    _write_config(root, plugins=[{"package": stale, "options": {}}])
    row = _row(_rows(root, home), "opencode_plugin")
    assert row.status == "blocking"
    assert row.message.startswith(
        f"The plugins entry registers {stale}, which is not this installation's "
        "plugin directory: OpenPhysics moved and the entry did not follow."
    )


_PLUGIN_CONSEQUENCE = (
    "Nothing stamps the per-subagent session id onto a brief, and OpenCode "
    "dispatches subagents in parallel, so the shared active-brief slot admits "
    "one id-less subagent at a time and a second parallel subagent's get_brief "
    "is refused."
)


@pytest.mark.parametrize("removal", ["-openphysics", "-*"])
def test_a_removal_after_our_entry_is_named_as_the_cause(
    tmp_path: Path, removal: str
) -> None:
    """A later removal disables the loaded plugin; Configure keeps it, so the
    remedy is the hand edit and the row offers no action."""
    root, home = _project(tmp_path)
    _write_config(root, plugins=[v2_hooks.plugin_spec(), removal])
    row = _row(_rows(root, home), "opencode_plugin")
    assert row.status == "blocking"
    assert row.message == (
        f'A later plugins entry in .opencode/opencode.json ("{removal}") disables '
        "the OpenPhysics plugin, so OpenCode 2 does not run it. "
        + _PLUGIN_CONSEQUENCE
    )
    assert row.remedy == (
        f'Remove "{removal}" from the plugins array of .opencode/opencode.json, '
        'or add "openphysics" after it, then start a new OpenCode session.'
    )
    assert row.setup_action_id is None


def test_a_removal_is_named_over_a_stale_entry_beside_it(tmp_path: Path) -> None:
    """With our entry loaded and then disabled, the removal is the cause, even
    when an entry a moved install left sits beside it."""
    root, home = _project(tmp_path)
    stale = "file:///opt/old/openphysics/hooks/_shim/opencode/v2"
    _write_config(root, plugins=[v2_hooks.plugin_spec(), stale, "-openphysics"])
    row = _row(_rows(root, home), "opencode_plugin")
    assert row.message.startswith(
        'A later plugins entry in .opencode/opencode.json ("-openphysics") '
        "disables the OpenPhysics plugin"
    )
    assert stale not in row.message


def test_a_re_enabled_plugin_is_ready(tmp_path: Path) -> None:
    root, home = _project(tmp_path)
    _write_config(root, plugins=[v2_hooks.plugin_spec(), "-openphysics", "openphysics"])
    assert _row(_rows(root, home), "opencode_plugin").status == "ready"


def test_a_removal_before_our_entry_has_no_effect(tmp_path: Path) -> None:
    root, home = _project(tmp_path)
    _write_config(root, plugins=["-openphysics", v2_hooks.plugin_spec()])
    assert _row(_rows(root, home), "opencode_plugin").status == "ready"


def test_a_missing_plugin_directory_is_blocking(tmp_path: Path, monkeypatch) -> None:
    root, home = _project(tmp_path)
    missing = tmp_path / "gone" / "v2"
    spec = v2_hooks.plugin_spec()
    monkeypatch.setattr(v2_hooks, "packaged_plugin_dir", lambda: missing)
    _write_config(root, plugins=[{**spec, "package": missing.as_uri()}])
    row = _row(_rows(root, home), "opencode_plugin")
    assert row.status == "blocking"
    assert row.message.startswith(
        f"The plugins entry names {missing}, which the installed OpenPhysics "
        "package does not carry."
    )
    assert row.remedy.startswith("Reinstall or upgrade OpenPhysics — the plugin directory")


@pytest.mark.parametrize(
    ("options", "fragment"),
    [
        ({}, "carries no interpreter in its options, so the plugin loads and registers no hook"),
        (
            {"python": "/gone/python"},
            "names the interpreter /gone/python, which does not exist, so every hook "
            "the plugin spawns fails",
        ),
    ],
)
def test_the_interpreter_branches(tmp_path: Path, options: dict, fragment: str) -> None:
    root, home = _project(tmp_path)
    _write_config(
        root, plugins=[{"package": v2_hooks.packaged_plugin_dir().as_uri(), "options": options}]
    )
    row = _row(_rows(root, home), "opencode_plugin")
    assert row.status == "blocking"
    assert f"The OpenPhysics plugin entry {fragment}." in row.message


# --- the MCP call budget ------------------------------------------------------


def test_the_budget_row_reads_timeout_execution(tmp_path: Path) -> None:
    root, home = _project(tmp_path)
    row = _row(_rows(root, home), "opencode_mcp_timeout")
    assert row.status == "ready"
    assert row.message == (
        "mcp.servers.openphysics sets an explicit 300000 ms per-call timeout."
    )


@pytest.mark.parametrize("timeout", [None, 300_000, {"startup": 1}, {"execution": 0}])
def test_a_missing_execution_budget_warns(tmp_path: Path, timeout) -> None:
    root, home = _project(tmp_path)
    entry = v2_config.openphysics_mcp_entry(command=["python", "-m", "openphysics.mcp.server"])
    if timeout is None:
        entry.pop("timeout")
    else:
        entry["timeout"] = timeout
    _write_config(root, mcp={"servers": {v2_config.MCP_SERVER_KEY: entry}})
    row = _row(_rows(root, home), "opencode_mcp_timeout")
    assert row.status == "warning"
    assert "OpenCode 2's own 12-hour default" in row.message
    assert "timeout.execution" in row.message


# --- the JSONC sibling --------------------------------------------------------


def test_a_sibling_that_lists_plugins_redefines_nothing(tmp_path: Path) -> None:
    root, home = _project(tmp_path)
    project_opencode_config_jsonc_path(root).write_text(
        '{"plugins": ["their-plugin"]}', encoding="utf-8"
    )
    rows = _rows(root, home)
    assert _row(rows, "opencode_config_jsonc").status == "ready"
    assert not [row for row in rows if row.id == "opencode_config_jsonc_plugins"]


def test_a_sibling_that_removes_the_plugin_is_reported(tmp_path: Path) -> None:
    root, home = _project(tmp_path)
    jsonc = project_opencode_config_jsonc_path(root)
    jsonc.write_text('// mine\n{"plugins": ["-openphysics"],}\n', encoding="utf-8")
    row = _row(_rows(root, home), "opencode_config_jsonc_plugins")
    assert row.status == "blocking"
    assert row.message == (
        f"{jsonc} removes the OpenPhysics plugin (-openphysics) after "
        "opencode.json is read, so OpenCode loads no plugin."
    )
    assert row.remedy == f"Remove that entry from {jsonc}."


def test_a_sibling_that_enables_the_plugin_again_is_not_reported(
    tmp_path: Path,
) -> None:
    """The sibling's entries apply in order after opencode.json's: a later
    entry selecting the plugin's id enables it again (plugin/supervisor.ts)."""
    root, home = _project(tmp_path)
    project_opencode_config_jsonc_path(root).write_text(
        '{"plugins": ["-*", "openphysics"]}', encoding="utf-8"
    )
    rows = _rows(root, home)
    assert not [row for row in rows if row.id == "opencode_config_jsonc_plugins"]


@pytest.mark.parametrize(
    ("plugins", "named"),
    [
        (["openphysics", "-*"], "-*"),
        (["-openphysics"], "-openphysics"),
        (["-*", "openphysics", "-openphysics"], "-openphysics"),
    ],
)
def test_a_sibling_whose_last_selecting_entry_removes_the_plugin_is_reported(
    tmp_path: Path, plugins: list[str], named: str
) -> None:
    root, home = _project(tmp_path)
    jsonc = project_opencode_config_jsonc_path(root)
    jsonc.write_text(json.dumps({"plugins": plugins}), encoding="utf-8")
    row = _row(_rows(root, home), "opencode_config_jsonc_plugins")
    assert row.status == "blocking"
    assert row.message == (
        f"{jsonc} removes the OpenPhysics plugin ({named}) after "
        "opencode.json is read, so OpenCode loads no plugin."
    )
    assert row.remedy == f"Remove that entry from {jsonc}."


def test_a_sibling_that_redefines_mcp_still_warns(tmp_path: Path) -> None:
    root, home = _project(tmp_path)
    project_opencode_config_jsonc_path(root).write_text(
        '{"mcp": {"servers": {}}}', encoding="utf-8"
    )
    row = _row(_rows(root, home), "opencode_config_jsonc")
    assert row.status == "warning"
    assert "mcp" in row.message


# --- the plugins entries over both layers ---------------------------------------


def _sibling_plugins(root: Path, plugins: object) -> Path:
    jsonc = project_opencode_config_jsonc_path(root)
    jsonc.write_text("// mine\n" + json.dumps({"plugins": plugins}) + "\n", encoding="utf-8")
    return jsonc


def _sibling_plugin_rows(rows: list) -> list:
    return [row for row in rows if row.id == "opencode_config_jsonc_plugins"]


@pytest.mark.parametrize("enabling", [["openphysics"], "openphysics", ["*"]])
def test_a_sibling_that_enables_the_plugin_after_a_removal_in_opencode_json_is_ready(
    tmp_path: Path, enabling: object
) -> None:
    """OpenCode 2 applies the ``plugins`` entries of every layer in order, so a
    sibling entry selecting the plugin's id enables what a removal in
    ``opencode.json`` disabled; a bare string is one entry."""
    root, home = _project(tmp_path)
    _write_config(root, plugins=[v2_hooks.plugin_spec(), "-openphysics"])
    _sibling_plugins(root, enabling)
    rows = _rows(root, home)
    row = _row(rows, "opencode_plugin")
    assert row.status == "ready", row.message
    assert not _sibling_plugin_rows(rows)
    assert v2_hooks.hook_firing_surface(root).registered is True
    registration = v2_hooks.plugin_registration(root)
    assert (registration.entry_present, registration.disabled) == (True, False)


@pytest.mark.parametrize("removal", [["-openphysics"], "-openphysics"])
def test_a_removal_in_the_sibling_is_the_sibling_row_s_to_report(
    tmp_path: Path, removal: object
) -> None:
    """The plugin row goes on to its other tests and the sibling row names the
    removal; the firing surface sees the plugin disabled."""
    root, home = _project(tmp_path)
    jsonc = _sibling_plugins(root, removal)
    rows = _rows(root, home)
    [sibling_row] = _sibling_plugin_rows(rows)
    assert sibling_row.status == "blocking"
    assert sibling_row.message == (
        f"{jsonc} removes the OpenPhysics plugin (-openphysics) after "
        "opencode.json is read, so OpenCode loads no plugin."
    )
    assert _row(rows, "opencode_plugin").status == "ready"
    assert v2_hooks.hook_firing_surface(root).registered is False
    registration = v2_hooks.plugin_registration(root)
    assert (registration.entry_present, registration.disabled) == (True, True)


def test_a_bad_interpreter_under_a_removal_in_the_sibling_is_the_plugin_row_s(
    tmp_path: Path,
) -> None:
    """The entry is present whether or not a removal follows it, so the plugin
    row still reads its interpreter."""
    root, home = _project(tmp_path)
    _write_config(
        root,
        plugins=[
            {"package": v2_hooks.packaged_plugin_dir().as_uri(), "options": {"python": "/gone/python"}}
        ],
    )
    _sibling_plugins(root, ["-openphysics"])
    rows = _rows(root, home)
    row = _row(rows, "opencode_plugin")
    assert row.status == "blocking"
    assert (
        "The OpenPhysics plugin entry names the interpreter /gone/python, which does "
        "not exist, so every hook the plugin spawns fails."
    ) in row.message
    assert _sibling_plugin_rows(rows)


def test_a_removal_in_the_sibling_without_our_entry_in_opencode_json_is_reported_as_before(
    tmp_path: Path,
) -> None:
    """The sibling row's rule reads its entries after the entry Configure
    writes; the plugin row names the missing entry."""
    root, home = _project(tmp_path)
    _write_config(root, plugins=["their-plugin"])
    jsonc = _sibling_plugins(root, ["-openphysics"])
    rows = _rows(root, home)
    [sibling_row] = _sibling_plugin_rows(rows)
    assert sibling_row.message.startswith(f"{jsonc} removes the OpenPhysics plugin (-openphysics)")
    row = _row(rows, "opencode_plugin")
    assert row.status == "blocking"
    assert row.message.startswith(
        ".opencode/opencode.json has no OpenPhysics plugin entry that OpenCode 2 would load."
    )


def test_with_a_removal_in_both_layers_the_sibling_s_decides_until_it_is_gone(
    tmp_path: Path,
) -> None:
    root, home = _project(tmp_path)
    _write_config(root, plugins=[v2_hooks.plugin_spec(), "-*"])
    jsonc = _sibling_plugins(root, ["-openphysics"])
    rows = _rows(root, home)
    [sibling_row] = _sibling_plugin_rows(rows)
    assert "(-openphysics)" in sibling_row.message
    assert _row(rows, "opencode_plugin").status == "ready"
    assert v2_hooks.hook_firing_surface(root).registered is False

    jsonc.unlink()
    rows = _rows(root, home)
    assert not _sibling_plugin_rows(rows)
    row = _row(rows, "opencode_plugin")
    assert row.status == "blocking"
    assert row.message.startswith(
        'A later plugins entry in .opencode/opencode.json ("-*") disables the '
        "OpenPhysics plugin"
    )
    assert v2_hooks.hook_firing_surface(root).registered is False


# --- the session database -----------------------------------------------------

_CAVEAT = (
    "A database set on the background service with 'opencode service set env "
    "OPENCODE_DB' is not visible here."
)


def test_the_database_row_asks_debug_paths_db(tmp_path: Path, monkeypatch) -> None:
    root, home = _project(tmp_path)
    binary = _binary(tmp_path)
    reported = home / ".local" / "share" / "opencode" / "opencode.db"
    calls = _answers(
        monkeypatch,
        {("--version",): "opencode v2.1.2", ("debug", "paths", "db"): str(reported)},
    )
    row = _row(_rows(root, home, executable=binary), "opencode_database")
    assert ("debug", "paths", "db") in calls
    assert ("db", "path") not in calls
    assert row.status == "ready"
    assert row.message.startswith(
        f"OpenCode's command line names {reported} as its session database, which "
        "transcript observation reads — "
    )
    assert row.message.endswith(_CAVEAT)


def test_the_ready_file_row_s_source_clause_reads_as_on_opencode_1(
    tmp_path: Path, monkeypatch
) -> None:
    """The ready-file row's source clause reads as OpenCode 1's: the rule's
    provenance plus ", and confirmed here by the binary", or the probe's
    provenance alone."""
    root, home = _project(tmp_path)
    binary = _binary(tmp_path)
    reported = home / ".local" / "share" / "opencode" / "opencode.db"
    _answers(
        monkeypatch,
        {("--version",): "opencode v2.1.2", ("debug", "paths", "db"): str(reported)},
    )
    row = _row(_rows(root, home, executable=binary), "opencode_database")
    assert row.message == (
        f"OpenCode's command line names {reported} as its session database, which "
        "transcript observation reads — named by OpenCode's own "
        "$OPENCODE_DB/channel rule, and confirmed here by the binary. " + _CAVEAT
    )
    paths = resolve_opencode_paths(env=_env(home), database=str(reported))
    row = _row(
        readiness.readiness_checks(
            root, provider_name=PROVIDER, env=_env(home, executable=binary), paths=paths
        ),
        "opencode_database",
    )
    assert row.message == (
        f"OpenCode's command line names {reported} as its session database, which "
        "transcript observation reads — the path `opencode debug paths db` "
        "reported when the adapter resolved its paths. " + _CAVEAT
    )


def test_an_in_memory_answer_carries_the_caveat(tmp_path: Path, monkeypatch) -> None:
    root, home = _project(tmp_path)
    binary = _binary(tmp_path)
    _answers(
        monkeypatch,
        {("--version",): "opencode v2.1.2", ("debug", "paths", "db"): ":memory:"},
    )
    paths = resolve_opencode_paths(env=_env(home), database=":memory:")
    row = _row(
        readiness.readiness_checks(
            root, provider_name=PROVIDER, env=_env(home, executable=binary), paths=paths
        ),
        "opencode_database",
    )
    assert row.status == "ready"
    assert row.message.startswith("OpenCode's command line names an in-memory database")
    assert row.message.endswith(_CAVEAT)


def test_a_disagreement_names_the_command_line_s_answer(tmp_path: Path, monkeypatch) -> None:
    root, home = _project(tmp_path)
    binary = _binary(tmp_path)
    reported = home / ".local" / "share" / "opencode" / "opencode-local.db"
    _answers(
        monkeypatch,
        {("--version",): "opencode v2.1.2", ("debug", "paths", "db"): str(reported)},
    )
    row = _row(_rows(root, home, executable=binary), "opencode_database")
    assert row.status == "warning"
    assert row.message.startswith(
        f"OpenCode's command line names {reported} as its session database, and "
        "transcript observation reads "
    )
    assert row.message.endswith(_CAVEAT)


def test_the_probe_command_is_named_as_opencode_2_s(tmp_path: Path, monkeypatch) -> None:
    root, home = _project(tmp_path)
    binary = _binary(tmp_path)
    _answers(monkeypatch, {("--version",): "opencode v2.1.2"})
    row = _row(_rows(root, home, executable=binary), "opencode_database")
    assert row.status == "unknown"
    assert "`opencode debug paths db` did not answer this time" in row.message
    assert row.remedy == "Run `opencode debug paths db` yourself to see what it answers."
    assert "db path`" not in row.message


# --- configure ------------------------------------------------------------------


def test_configure_retires_first_then_writes_the_opencode_2_form(tmp_path: Path) -> None:
    root, home = _project(tmp_path)
    project_opencode_config_path(root).unlink()
    stale = root / ".claude" / "skills" / "openphysics-git"
    stale.mkdir(parents=True)
    (stale / "SKILL.md").write_text(
        "---\nname: openphysics-git\ndescription: x\n---\n\nbody\n", encoding="utf-8"
    )

    result = readiness.run_setup_action(
        readiness.CONFIGURE_ACTION_ID, root, provider_name=PROVIDER
    )

    assert not stale.exists()
    assert any("openphysics-git" in item for item in result.metadata["retired"])
    written = json.loads(project_opencode_config_path(root).read_text(encoding="utf-8"))
    assert rendered_major(written) == 2
    assert written["plugins"] == [v2_hooks.plugin_spec()]
    assert written["mcp"]["servers"]["openphysics"]["codemode"] is False


def test_the_configure_result_reads_as_on_opencode_1(tmp_path: Path) -> None:
    """The OpenCode 2 configure action's result reads as OpenCode 1's text."""
    from openphysics.providers.opencode_paths import project_agents_dir, project_skills_dir

    root, _home = _project(tmp_path)
    result = readiness.run_setup_action(
        readiness.CONFIGURE_ACTION_ID, root, provider_name=PROVIDER
    )
    assert result.message == (
        "Wrote the OpenPhysics MCP server and attribution plugin into "
        f"{project_opencode_config_path(root)}, and prepared "
        f"{project_agents_dir(root)} and {project_skills_dir(root)}. Compose to "
        "fill them. A running OpenCode session picks a recomposed agent up at its "
        "next turn, so recompose between turns rather than during one."
    )


def test_the_dismiss_action_records_through_the_sweep(tmp_path: Path) -> None:
    root, home = _project(tmp_path)
    result = readiness.run_setup_action(
        readiness.DISMISS_ACTION_ID,
        root,
        provider_name=PROVIDER,
        paths=resolve_opencode_paths(env=_env(home), database=":memory:"),
        env=_env(home),
    )
    assert result.action_id == readiness.DISMISS_ACTION_ID
    assert (root / ".openphysics" / "coexistence_dismissals.json").is_file()


def test_an_unknown_action_is_refused(tmp_path: Path) -> None:
    root, _home = _project(tmp_path)
    with pytest.raises(ValueError):
        readiness.run_setup_action("nope", root, provider_name=PROVIDER)


# --- the mismatch state, the omission rule, the mixed file -------------------


def _write_v1_config(root: Path) -> Path:
    from openphysics.providers.opencode import config as v1_config
    from openphysics.providers.opencode import hooks_settings as v1_hooks

    config = {
        "mcp": {
            v1_config.MCP_SERVER_KEY: v1_config.openphysics_mcp_entry(
                command=["python", "-m", "openphysics.mcp.server"]
            )
        },
        "plugin": [v1_hooks.plugin_spec()],
    }
    path = project_opencode_config_path(root)
    path.write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")
    return path


_PROBED_2_REST = (
    " this project is configured in the OpenCode 1 form: OpenCode will not load "
    "the OpenPhysics plugin, so subagent work is not attributed, and it runs the "
    "tool connection under Code Mode rather than as native tools."
)
_CONFIGURE_REMEDY = (
    "Run 'Configure OpenCode for this project' (an OpenCode upgrade recomposes "
    "by itself), then start a new OpenCode session."
)
_NO_BINARY_REMEDY = (
    "Install OpenCode, or set OPENPHYSICS_OPENCODE_PATH to the binary you run."
)


def test_a_file_in_the_opencode_1_form_is_the_version_row_s_mismatch(
    tmp_path: Path, monkeypatch
) -> None:
    root, home = _project(tmp_path)
    _write_v1_config(root)
    binary = _binary(tmp_path)
    _answers(monkeypatch, {("--version",): "opencode v2.1.2"})
    row = _row(_rows(root, home, executable=binary), "opencode_binary")
    assert row.status == "warning"
    assert row.label == "OpenCode CLI"
    assert row.message == "OpenCode 2.1.2 is installed, but" + _PROBED_2_REST
    assert row.remedy == _CONFIGURE_REMEDY
    assert row.setup_action_id == "opencode.configure"


@pytest.mark.parametrize(
    ("binary_found", "evidence", "prefix"),
    [
        (
            True,
            "database",
            "{executable} did not report a version; its session database is "
            "OpenCode 2's, and",
        ),
        (
            True,
            "default",
            "{executable} did not report a version and its session database says "
            "nothing; OpenPhysics assumes OpenCode 2, and",
        ),
        (
            False,
            "database",
            "No opencode binary was found; the session database is OpenCode 2's, and",
        ),
        (
            False,
            "default",
            "No opencode binary was found and the session database says nothing; "
            "OpenPhysics assumes OpenCode 2, and",
        ),
        (
            False,
            "banner",
            "No opencode binary was found now; the one last seen was OpenCode "
            "2.1.2, and",
        ),
    ],
    ids=[
        "binary-database",
        "binary-default",
        "no-binary-database",
        "no-binary-default",
        "no-binary-remembered-banner",
    ],
)
def test_the_mismatch_prefix_says_what_the_major_rests_on(
    tmp_path: Path, monkeypatch, binary_found: bool, evidence: str, prefix: str
) -> None:
    root, home = _project(tmp_path)
    _write_v1_config(root)
    binary = _binary(tmp_path)
    _answers(monkeypatch, {})
    probe.reset_version_memo()
    if evidence == "banner":
        probe.seed_version_memo(tmp_path / "gone" / "opencode", (2, 1, 2), evidence="banner")
    else:
        probe.seed_version_memo(None, None, evidence=evidence, major=2)
    rows = _rows(root, home, **({"executable": binary} if binary_found else {}))
    row = _row(rows, "opencode_binary")
    assert row.status == "warning"
    assert row.message == prefix.format(executable=binary) + _PROBED_2_REST
    # With no binary the remedy is the no-binary row's, and no action is offered.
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
    _write_v1_config(root)
    ids = [row.id for row in _rows(root, home)]
    assert "opencode_config" not in ids
    assert "opencode_plugin" not in ids
    assert "opencode_mcp_timeout" not in ids
    assert ids.count("opencode_binary") == 1


def _hand_edit_remedy(root: Path, config: dict) -> str:
    """The approved remedy over the OpenCode 2 hand edits, for the entries the
    configure action writes."""
    from openphysics.providers.opencode.adapter import OpenCodeAdapter

    mcp_entry = v2_config.openphysics_mcp_entry(
        command=OpenCodeAdapter._mcp_server_command(root.resolve())
    )
    return v1_readiness._CANNOT_REWRITE_REMEDY.format(
        edits=v2_config.hand_edits(
            config, mcp_entry=mcp_entry, plugin_target=v2_hooks.plugin_spec()
        )
    )


def _refuse_edits(path: Path) -> dict:
    """A comment, and ``mcp`` written twice: a duplicate key on the path every
    write edits, which the editor refuses. The parse keeps the later one."""
    text = path.read_text(encoding="utf-8")
    path.write_text('// mine\n{\n  "mcp": "shadowed",' + text[1:], encoding="utf-8")
    return v2_config.read_opencode_config(path)


def test_a_jsonc_file_in_the_other_form_omits_its_rows_as_a_plain_one_does(
    tmp_path: Path,
) -> None:
    root, home = _project(tmp_path)
    path = _write_v1_config(root)
    path.write_text("// mine\n" + path.read_text(encoding="utf-8"), encoding="utf-8")
    ids = [row.id for row in _rows(root, home)]
    assert "opencode_config" not in ids
    assert "opencode_plugin" not in ids


def test_a_jsonc_file_in_the_other_form_the_writer_cannot_rewrite_keeps_its_rows(
    tmp_path: Path, monkeypatch
) -> None:
    root, home = _project(tmp_path)
    config = _refuse_edits(_write_v1_config(root))
    _answers(monkeypatch, {("--version",): "opencode v2.1.2"})
    rows = _rows(root, home, executable=_binary(tmp_path))
    assert _row(rows, "opencode_config").status == "blocking"
    assert _row(rows, "opencode_config").remedy == _hand_edit_remedy(root, config)
    assert _row(rows, "opencode_plugin").status == "blocking"
    binary_row = _row(rows, "opencode_binary")
    assert binary_row.message.endswith(_PROBED_2_REST)
    assert binary_row.remedy == _hand_edit_remedy(root, config)
    assert 'under "mcp.servers"' in binary_row.remedy
    # With no binary found the remedy is the no-binary row's.
    rows = _rows(root, home)
    assert _row(rows, "opencode_binary").remedy == _NO_BINARY_REMEDY
    assert _row(rows, "opencode_config").status == "blocking"


def test_no_mismatch_for_a_file_in_neither_form(tmp_path: Path) -> None:
    root, home = _project(tmp_path)
    _write_config(root, mcp={}, plugins=[])
    rows = _rows(root, home)
    assert "configured in" not in _row(rows, "opencode_binary").message
    assert _row(rows, "opencode_config").status == "blocking"


def test_a_file_in_both_forms_is_the_configuration_row_s_mixed_file(
    tmp_path: Path,
) -> None:
    from openphysics.providers.opencode import hooks_settings as v1_hooks

    root, home = _project(tmp_path)
    path = _write_config(root, plugin=[v1_hooks.plugin_spec()])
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
    assert "configured in" not in _row(rows, "opencode_binary").message
    assert _row(rows, "opencode_plugin").status == "ready"


# --- root guidance ----------------------------------------------------------


def test_the_root_guidance_row_is_ready_over_agents_md(tmp_path: Path) -> None:
    root, home = _project(tmp_path)
    row = _row(_rows(root, home), "opencode_root_guidance")
    assert row.status == "ready"
    assert row.message == (
        "The OpenPhysics guidance block is installed in AGENTS.md, the root "
        "guidance file OpenCode 2 reads for this workspace; a change is picked up "
        "before the next model request."
    )


def test_a_block_in_claude_md_alone_is_not_installed_guidance(tmp_path: Path) -> None:
    """OpenCode 2 reads no CLAUDE.md, so a block an OpenCode 1 compose put there
    is not the installed guidance."""
    root, home = _project(tmp_path)
    (root / "AGENTS.md").unlink()
    (root / "CLAUDE.md").write_text(
        render_managed_guidance("", "# guidance"), encoding="utf-8"
    )
    row = _row(_rows(root, home), "opencode_root_guidance")
    assert row.status == "warning"
    assert row.message == (
        "OpenPhysics root guidance is not installed in AGENTS.md, the root "
        "guidance file OpenCode 2 reads for this workspace. It is written on "
        "compose and picked up before the next model request."
    )


def test_a_drifted_block_is_picked_up_before_the_next_request(tmp_path: Path) -> None:
    root, home = _project(tmp_path)
    (root / "AGENTS.md").write_text(render_managed_guidance("", "# other"), encoding="utf-8")
    row = _row(_rows(root, home), "opencode_root_guidance")
    assert row.status == "warning"
    assert row.message == (
        "The OpenPhysics guidance block in AGENTS.md differs from the generated "
        "bundle; recompose to realign it. OpenCode 2 picks the update up before "
        "the next model request."
    )


def test_no_staging_copy_leaves_the_root_guidance_unknown(tmp_path: Path) -> None:
    root, home = _project(tmp_path)
    (root / ".openphysics" / "generated" / "opencode" / "root_guidance.md").unlink()
    assert _row(_rows(root, home), "opencode_root_guidance").status == "unknown"


# --- the coexistence sweep --------------------------------------------------


def _skill(directory: Path) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "SKILL.md").write_text(
        f"---\nname: {directory.name}\ndescription: a skill.\n---\n\nbody\n",
        encoding="utf-8",
    )
    return directory


def _sweep(rows: list) -> dict:
    return {row.id: row for row in rows if row.id.startswith("opencode_coexistence")}


def test_a_clean_workspace_sweeps_silently(tmp_path: Path) -> None:
    root, home = _project(tmp_path)
    assert _sweep(_rows(root, home)) == {}


def test_a_global_claude_md_draws_no_row(tmp_path: Path) -> None:
    root, home = _project(tmp_path)
    (home / ".claude").mkdir()
    (home / ".claude" / "CLAUDE.md").write_text("global rules\n", encoding="utf-8")
    assert "opencode_coexistence_global_claude_prompt" not in _sweep(_rows(root, home))


def test_claude_code_skills_are_reported_dismiss_only(tmp_path: Path, monkeypatch) -> None:
    """The flags live in the background service's environment, which the daemon
    does not read, so even a flag in the daemon's own leaves the row standing."""
    root, home = _project(tmp_path)
    _skill(root / ".claude" / "skills" / "their-skill")
    env = {**_env(home), "OPENCODE_DISABLE_CLAUDE_CODE_SKILLS": "1"}
    rows = readiness.readiness_checks(root, provider_name=PROVIDER, env=env)
    row = _sweep(rows)["opencode_coexistence_claude_user_skills"]
    assert row.status == "warning"
    assert row.message == (
        "OpenCode 2 also loads skills from .claude/skills (their-skill), at a lower "
        "precedence than .opencode/skills: a Claude Code skill with the same name "
        "as a composed one is shadowed, and the others are offered to OpenPhysics "
        "agents beside the composed ones and count against the same per-agent "
        "listing."
    )
    assert row.remedy == (
        "Dismiss this if you want them read here. To stop OpenCode 2 reading "
        ".claude/skills, set the flag on its background service — opencode "
        "service set env OPENCODE_DISABLE_CLAUDE_CODE_SKILLS 1, which stops the "
        "running service, then opencode service start. OpenPhysics does not read "
        "the service's managed variables, so dismissing is what clears this row."
    )
    assert row.setup_action_id == "opencode.dismiss_coexistence_findings"


def test_a_project_collision_is_a_warning_naming_the_shadowed_copy(
    tmp_path: Path,
) -> None:
    root, home = _project(tmp_path)
    _skill(root / ".opencode" / "skill" / "openphysics-git")
    _skill(root / ".claude" / "skills" / "openphysics-git")
    row = _sweep(_rows(root, home))["opencode_coexistence_skill_collision:openphysics-git"]
    assert row.status == "warning"
    assert row.message == (
        "openphysics-git exists under .claude/skills and .opencode/skill. "
        "OpenCode 2 loads the .opencode copy and ignores the other."
    )
    assert row.remedy == (
        "Run 'Configure OpenCode for this project' to retire the Claude Code copy, "
        "or dismiss this if you keep it on purpose."
    )
    assert row.setup_action_id == "opencode.configure"


def test_a_home_collision_is_a_dismissible_warning(tmp_path: Path) -> None:
    root, home = _project(tmp_path)
    _skill(root / ".opencode" / "skill" / "openphysics-git")
    _skill(home / ".claude" / "skills" / "openphysics-git")
    sweep = _sweep(_rows(root, home))
    assert list(sweep) == ["opencode_coexistence_skill_collision_home:openphysics-git"]
    row = sweep["opencode_coexistence_skill_collision_home:openphysics-git"]
    assert row.status == "warning"
    assert row.remedy == (
        "Dismiss this if you keep the copy under your home directory; OpenPhysics "
        "never removes it."
    )
    assert row.setup_action_id == "opencode.dismiss_coexistence_findings"


def test_claude_md_prose_is_reported_unread(tmp_path: Path) -> None:
    """OpenCode 2 reads AGENTS.md only, with or without an AGENTS.md present."""
    root, home = _project(tmp_path)
    (root / "AGENTS.md").unlink()
    (root / "CLAUDE.md").write_text("Always cite the lemma.\n", encoding="utf-8")
    row = _sweep(_rows(root, home))["opencode_coexistence_shadowed_claude_md"]
    assert row.status == "warning"
    assert row.message == (
        "CLAUDE.md holds guidance of its own, and OpenCode 2 reads AGENTS.md "
        "only: nothing in CLAUDE.md reaches an OpenCode session."
    )
    assert row.remedy == (
        "Move the guidance you want OpenCode to see into AGENTS.md. OpenPhysics "
        "never copies your prose."
    )


def test_a_claude_md_holding_only_our_block_is_not_unread(tmp_path: Path) -> None:
    root, home = _project(tmp_path)
    (root / "CLAUDE.md").write_text(
        render_managed_guidance("", "# guidance"), encoding="utf-8"
    )
    assert "opencode_coexistence_shadowed_claude_md" not in _sweep(_rows(root, home))


def test_dismissing_records_and_clears_the_opencode_2_findings(tmp_path: Path) -> None:
    root, home = _project(tmp_path)
    _skill(root / ".opencode" / "skill" / "openphysics-git")
    _skill(home / ".claude" / "skills" / "openphysics-git")
    _skill(root / ".claude" / "skills" / "their-skill")
    env = _env(home)
    result = readiness.run_setup_action(
        readiness.DISMISS_ACTION_ID,
        root,
        provider_name=PROVIDER,
        paths=resolve_opencode_paths(env=env, database=":memory:"),
        env=env,
    )
    assert result.metadata["dismissed"] == [
        "opencode_coexistence_claude_user_skills",
        "opencode_coexistence_skill_collision_home:openphysics-git",
    ]
    assert _sweep(_rows(root, home)) == {}


# --- a guidance file that is not UTF-8 --------------------------------------


_LATIN_1 = "café notes ÿ\n".encode("latin-1")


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
    assert row.message == (
        "AGENTS.md cannot be read as UTF-8, so whether it holds the OpenPhysics "
        "guidance block cannot be told; the next compose leaves it untouched."
    )
    assert row.remedy is None
    assert row.setup_action_id is None


@pytest.mark.skipif(
    os.name != "posix" or (hasattr(os, "geteuid") and os.geteuid() == 0),
    reason="permission bits do not restrict this user",
)
def test_an_unreadable_agents_md_reads_as_one_the_compose_cannot_write(tmp_path: Path) -> None:
    root, home = _project(tmp_path)
    target = root / "AGENTS.md"
    target.chmod(0o000)
    try:
        rows = _rows(root, home)
    finally:
        target.chmod(0o644)
    row = _row(rows, "opencode_root_guidance")
    assert row.status == "warning"
    assert row.message == (
        f"OpenPhysics root guidance is not installed in {target}, and the file "
        f"cannot be written ({os.strerror(13)})."
    )
    # The sweep could not read the file either, and the row naming it is
    # labelled for a file as much as for a directory.
    unreadable = _row(rows, "opencode_unreadable_paths")
    assert unreadable.label == "Unreadable paths"
    assert str(target) in unreadable.message


def test_a_latin_1_claude_md_costs_the_unread_row_alone(tmp_path: Path) -> None:
    root, home = _project(tmp_path)
    clean = [row.id for row in _rows(root, home)]
    (root / "CLAUDE.md").write_bytes(
        _LATIN_1 + render_managed_guidance("", "# guidance").encode("utf-8")
    )
    rows = _rows(root, home)
    assert [row.id for row in rows] == clean
    assert _sweep(rows) == {}


def test_an_unexpandable_executable_override_is_no_binary(tmp_path: Path) -> None:
    root, home = _project(tmp_path)
    env = {**_env(home), "OPENPHYSICS_OPENCODE_PATH": "~nosuchuser-o3c-2/opencode"}
    rows = readiness.readiness_checks(root, provider_name=PROVIDER, env=env)
    row = _row(rows, "opencode_binary")
    assert row.status == "warning"
    assert row.message == (
        "OPENPHYSICS_OPENCODE_PATH is set to ~nosuchuser-o3c-2/opencode, which is not an "
        "OpenCode binary OpenPhysics can run, so its version, the session database "
        "it opens, and the plugin it loads cannot be confirmed. Composed artifacts "
        "are still written, in the OpenCode 2 forms."
    )
    assert row.remedy == (
        "Point OPENPHYSICS_OPENCODE_PATH at the binary you run, or unset it to use "
        "the one on PATH."
    )


# --- the form state: a partial or unwritable other form ----------------------


def _v1_entries(*, mcp: bool, plugin: bool, **overrides: object) -> dict[str, object]:
    from openphysics.providers.opencode import config as v1_config
    from openphysics.providers.opencode import hooks_settings as v1_hooks

    config: dict[str, object] = {}
    if mcp:
        config["mcp"] = {
            v1_config.MCP_SERVER_KEY: v1_config.openphysics_mcp_entry(
                command=["python", "-m", "openphysics.mcp.server"]
            )
        }
    if plugin:
        config["plugin"] = [v1_hooks.plugin_spec()]
    config.update(overrides)
    return config


def _write_raw(root: Path, config: dict[str, object]) -> Path:
    path = project_opencode_config_path(root)
    path.write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")
    return path


@pytest.mark.parametrize(
    ("mcp", "plugin"), [(True, False), (False, True)], ids=["mcp-only", "plugin-only"]
)
def test_a_partial_other_form_is_no_mismatch(
    tmp_path: Path, mcp: bool, plugin: bool
) -> None:
    """One of the other major's entries is not its complete form: the ordinary
    rows stand and name what is missing."""
    root, home = _project(tmp_path)
    path = _write_raw(root, _v1_entries(mcp=mcp, plugin=plugin))
    rows = _rows(root, home)
    assert "configured in" not in _row(rows, "opencode_binary").message
    row = _row(rows, "opencode_config")
    assert row.status == "blocking"
    assert row.message.startswith(
        f"{path} does not carry mcp.servers.openphysics and a plugins entry."
    )
    assert _row(rows, "opencode_plugin").status == "blocking"


def test_an_unwritable_partial_other_form_keeps_its_blocking_rows(
    tmp_path: Path,
) -> None:
    """``plugins: 5`` is a shape the OpenCode 2 upsert refuses."""
    root, home = _project(tmp_path)
    _write_raw(root, _v1_entries(mcp=True, plugin=False, plugins=5))
    rows = _rows(root, home)
    assert "configured in" not in _row(rows, "opencode_binary").message
    assert _row(rows, "opencode_config").status == "blocking"
    assert _row(rows, "opencode_plugin").status == "blocking"


def test_an_unwritable_complete_other_form_keeps_its_blocking_rows(
    tmp_path: Path,
) -> None:
    """The mismatch state reports the complete other form; Configure cannot
    rewrite a file the upsert refuses, so the configuration and plugin rows
    stay."""
    root, home = _project(tmp_path)
    _write_raw(root, _v1_entries(mcp=True, plugin=True, plugins=5))
    rows = _rows(root, home)
    assert _row(rows, "opencode_binary").message.endswith(_PROBED_2_REST)
    assert _row(rows, "opencode_config").status == "blocking"
    assert _row(rows, "opencode_plugin").status == "blocking"


# --- collisions: one row per shadowed stem ----------------------------------


def _dismiss(root: Path, home: Path):
    env = _env(home)
    return readiness.run_setup_action(
        readiness.DISMISS_ACTION_ID,
        root,
        provider_name=PROVIDER,
        paths=resolve_opencode_paths(env=env, database=":memory:"),
        env=env,
    )


def test_a_multi_stem_collision_is_one_row_per_stem(tmp_path: Path) -> None:
    root, home = _project(tmp_path)
    for stem in ("openphysics-git", "openphysics-lit"):
        _skill(root / ".opencode" / "skill" / stem)
        _skill(root / ".claude" / "skills" / stem)
    _skill(home / ".claude" / "skills" / "openphysics-git")
    sweep = _sweep(_rows(root, home))
    assert list(sweep) == [
        "opencode_coexistence_skill_collision:openphysics-git",
        "opencode_coexistence_skill_collision:openphysics-lit",
        "opencode_coexistence_skill_collision_home:openphysics-git",
    ]
    for row_id, row in sweep.items():
        stem = row_id.rsplit(":", 1)[1]
        assert row.message == (
            f"{stem} exists under .claude/skills and .opencode/skill. "
            "OpenCode 2 loads the .opencode copy and ignores the other."
        )
        assert row.status == "warning"


def test_a_collision_is_dismissed_per_stem(tmp_path: Path) -> None:
    """A stem that starts colliding after a dismissal is reported on its own;
    the stems dismissed before stay silent."""
    root, home = _project(tmp_path)
    _skill(root / ".opencode" / "skill" / "openphysics-git")
    _skill(root / ".claude" / "skills" / "openphysics-git")
    _skill(root / ".opencode" / "skill" / "openphysics-lit")
    result = _dismiss(root, home)
    assert result.metadata["dismissed"] == [
        "opencode_coexistence_skill_collision:openphysics-git"
    ]
    assert _sweep(_rows(root, home)) == {}

    _skill(root / ".claude" / "skills" / "openphysics-lit")
    assert list(_sweep(_rows(root, home))) == [
        "opencode_coexistence_skill_collision:openphysics-lit"
    ]


# --- the unread CLAUDE.md row and the instructions array ---------------------


@pytest.mark.parametrize(
    ("instructions", "reported"),
    [
        (["CLAUDE.md"], False),
        (["./CLAUDE.md"], False),
        (["CONTRIBUTING.md"], True),
        (None, True),
    ],
    ids=["named", "named-dot-slash", "another-file", "no-instructions"],
)
def test_claude_md_named_in_instructions_is_not_unread(
    tmp_path: Path, instructions: list[str] | None, reported: bool
) -> None:
    """OpenCode 2 loads a file the project config's ``instructions`` names
    beside ``AGENTS.md``, so a ``CLAUDE.md`` named there is read."""
    root, home = _project(tmp_path)
    (root / "CLAUDE.md").write_text("Always cite the lemma.\n", encoding="utf-8")
    if instructions is not None:
        _write_config(root, instructions=instructions)
    sweep = _sweep(_rows(root, home))
    assert ("opencode_coexistence_shadowed_claude_md" in sweep) is reported


def test_claude_md_named_by_its_absolute_path_is_not_unread(tmp_path: Path) -> None:
    root, home = _project(tmp_path)
    (root / "CLAUDE.md").write_text("Always cite the lemma.\n", encoding="utf-8")
    _write_config(root, instructions=[str(root / "CLAUDE.md")])
    assert "opencode_coexistence_shadowed_claude_md" not in _sweep(_rows(root, home))


# --- the review pins: the mixed file missing its keys, and its JSONC ---------


def _mixed(root: Path, *, complete: bool, jsonc: bool) -> Path:
    """A file in both forms; ``jsonc`` makes it one the editor refuses."""
    from openphysics.providers.opencode import hooks_settings as v1_hooks

    path = _write_config(
        root,
        plugin=[v1_hooks.plugin_spec()],
        **({} if complete else {"plugins": []}),
    )
    if jsonc:
        _refuse_edits(path)
    return path


def test_a_mixed_file_missing_this_major_s_keys_blocks(tmp_path: Path) -> None:
    root, home = _project(tmp_path)
    _mixed(root, complete=False, jsonc=False)
    rows = _rows(root, home)
    row = _row(rows, "opencode_config")
    assert row.status == "blocking"
    assert "in both the OpenCode 1 and the OpenCode 2 form" in row.message
    assert row.remedy == (
        "Run 'Configure OpenCode for this project', which keeps the installed "
        "OpenCode's form and removes the other."
    )
    assert "configured in" not in _row(rows, "opencode_binary").message


def test_a_mixed_jsonc_file_with_this_major_s_keys_names_the_hand_edits(
    tmp_path: Path,
) -> None:
    root, home = _project(tmp_path)
    path = _mixed(root, complete=True, jsonc=True)
    row = _row(_rows(root, home), "opencode_config")
    assert row.status == "warning"
    assert row.remedy == _hand_edit_remedy(root, v2_config.read_opencode_config(path))


def test_a_mixed_jsonc_file_missing_this_major_s_keys_names_the_hand_edits(
    tmp_path: Path,
) -> None:
    root, home = _project(tmp_path)
    path = _mixed(root, complete=False, jsonc=True)
    row = _row(_rows(root, home), "opencode_config")
    assert row.status == "blocking"
    assert row.remedy == _hand_edit_remedy(root, v2_config.read_opencode_config(path))


# --- a config file the daemon may not write ----------------------------------


_AS_ROOT = hasattr(os, "geteuid") and os.geteuid() == 0


@pytest.mark.skipif(os.name != "posix" or _AS_ROOT, reason="POSIX permissions")
def test_a_read_only_complete_other_form_keeps_its_rows(tmp_path: Path) -> None:
    """Configure cannot rewrite a file the daemon may not write, so the
    configuration and plugin rows stay beside the mismatch state."""
    root, home = _project(tmp_path)
    path = _write_v1_config(root)
    path.chmod(0o444)
    try:
        rows = _rows(root, home)
    finally:
        path.chmod(0o644)
    assert _row(rows, "opencode_binary").message.endswith(_PROBED_2_REST)
    assert _row(rows, "opencode_config").status == "blocking"
    assert _row(rows, "opencode_plugin").status == "blocking"


@pytest.mark.skipif(os.name != "posix" or _AS_ROOT, reason="POSIX permissions")
def test_configure_over_a_read_only_file_answers_rather_than_raising(
    tmp_path: Path,
) -> None:
    root, _home = _project(tmp_path)
    path = _write_v1_config(root)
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


# --- the retire pass retires into OpenCode 2 ---------------------------------


def _claude_md_only(tmp_path: Path) -> tuple[Path, Path]:
    """A guidance block in ``CLAUDE.md``, no ``AGENTS.md`` and no staging copy:
    OpenCode 1's target is ``CLAUDE.md`` then, and nothing proves the block
    stale; OpenCode 2's is ``AGENTS.md``, so the block is a previous compose's."""
    root = tmp_path / "project"
    home = tmp_path / "home"
    (root / ".openphysics").mkdir(parents=True)
    home.mkdir()
    (root / "CLAUDE.md").write_text(
        "# Mine\n\n" + render_managed_guidance("", "# old guidance"), encoding="utf-8"
    )
    return root, home


def test_the_sweep_names_the_block_opencode_2_would_retire(tmp_path: Path) -> None:
    from openphysics.providers import _retire

    root, home = _claude_md_only(tmp_path)
    assert _retire.retirable_artifacts(root, incoming=_retire.OPENCODE_1) == []

    row = _sweep(_rows(root, home))["opencode_coexistence_previous_harness"]
    assert row.label == "Artifacts from an earlier compose or configure"
    assert row.message == (
        "This workspace still carries OpenPhysics artifacts an earlier compose or "
        "configure wrote: CLAUDE.md."
    )


def test_configure_retires_into_opencode_2(tmp_path: Path) -> None:
    root, _home = _claude_md_only(tmp_path)

    result = readiness.run_setup_action(
        readiness.CONFIGURE_ACTION_ID, root, provider_name=PROVIDER
    )

    assert result.metadata["retired"] == ["CLAUDE.md (OpenPhysics managed guidance block)"]
    assert (root / "CLAUDE.md").read_text(encoding="utf-8") == "# Mine\n\n"


# --- the main persona's bare skill in the sweep ------------------------------------


def test_a_bare_openphysics_skill_in_both_trees_is_the_shadowed_copy_warning(
    tmp_path: Path,
) -> None:
    root, home = _project(tmp_path)
    _skill(root / ".opencode" / "skill" / "openphysics")
    _skill(root / ".claude" / "skills" / "openphysics")
    sweep = _sweep(_rows(root, home))
    row = sweep["opencode_coexistence_skill_collision:openphysics"]
    assert row.message == (
        "openphysics exists under .claude/skills and .opencode/skill. "
        "OpenCode 2 loads the .opencode copy and ignores the other."
    )
    assert "opencode_coexistence_claude_user_skills" not in sweep


def test_a_bare_openphysics_skill_left_by_claude_code_is_named_as_from_a_previous_compose(
    tmp_path: Path,
) -> None:
    root, home = _project(tmp_path)
    _skill(root / ".claude" / "skills" / "openphysics")
    _skill(root / ".claude" / "skills" / "openphysicsx")
    sweep = _sweep(_rows(root, home))
    row = sweep["opencode_coexistence_claude_openphysics_skills"]
    assert row.message.startswith(".claude/skills carries openphysics from an earlier")
    assert sweep["opencode_coexistence_claude_user_skills"].message.startswith(
        "OpenCode 2 also loads skills from .claude/skills (openphysicsx), "
    )


def test_a_bare_openphysics_skill_under_home_is_not_named_as_the_users(
    tmp_path: Path,
) -> None:
    """The home tree's copy of the main persona is ours by its exact name, as
    the project's is, so neither reaches the user-skills row."""
    root, home = _project(tmp_path)
    _skill(root / ".claude" / "skills" / "openphysics")
    _skill(home / ".claude" / "skills" / "openphysics")
    sweep = _sweep(_rows(root, home))
    row = sweep["opencode_coexistence_claude_openphysics_skills"]
    assert row.message.startswith(".claude/skills carries openphysics from an earlier")
    assert "opencode_coexistence_claude_user_skills" not in sweep


@pytest.mark.parametrize("good_last", [True, False])
def test_the_later_of_two_entries_naming_the_plugin_supplies_the_interpreter(
    tmp_path: Path, good_last: bool
) -> None:
    """OpenCode applies the entries in order, and a later entry naming the
    plugin directory loads it again with its own options."""
    import sys

    root, home = _project(tmp_path)
    package = v2_hooks.packaged_plugin_dir().as_uri()
    good = {"package": package, "options": {"python": sys.executable}}
    bad = {"package": package, "options": {"python": "/gone/python"}}
    _write_config(root, plugins=[bad, good] if good_last else [good, bad])
    registration = v2_hooks.plugin_registration(root)
    row = _row(_rows(root, home), "opencode_plugin")
    assert registration.interpreter == (sys.executable if good_last else "/gone/python")
    assert row.status == ("ready" if good_last else "blocking")
