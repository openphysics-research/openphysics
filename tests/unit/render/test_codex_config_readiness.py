"""The Codex readiness rows that lead to an edit of a Codex ``config.toml``.

Seven row states lead to one of the edits 'Fix MCP Routing' (or, in the
authoring checkout, the next compose) makes: the routing row when the routing
could not be read, when no entry exists, when the global entry serves the
workspace and when the entry names the wrong target; the project-root markers
row when a marker is missing; and the two hook rows. In each of them the row
asks the Codex TOML editor's dry run for the edit it depends on. Where the
edit can be made the row is as it always was; where it is refused, the row's
condition is followed by the refusal's message, its remedy is the refusal's,
and it keeps its action only where that remedy is the repair of the file.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

from openphysics.authoring_mode import MARKER_KIND, marker_path
from openphysics.providers import codex_toml
from openphysics.providers.codex import CodexAdapter
from openphysics.providers.codex_paths import project_codex_config_path

_AS_ROOT = hasattr(os, "geteuid") and os.geteuid() == 0
_POSIX_PERMISSIONS = pytest.mark.skipif(
    os.name != "posix" or _AS_ROOT, reason="POSIX permissions"
)

_ACTION = "codex.fix_mcp_routing"

_ATTRIBUTION_CONDITION = (
    "~/.codex/config.toml is missing the OpenPhysics PreToolUse attribution hook "
    "(openphysics.hooks.pre_call). The shared active-brief slot admits one id-less "
    "subagent at a time, so a second parallel subagent's get_brief is refused."
)
_ADVISORY_CONDITION = (
    "~/.codex/config.toml is missing one or more OpenPhysics liveness/advisory hooks "
    "(main_identity / turn_start / turn_end / subagent_stop). Agent presence and "
    "subagent-completion notices degrade to their backstops until registered."
)


class _Workspace:
    def __init__(self, tmp_path: Path, *, home_exists: bool = True) -> None:
        base = tmp_path.resolve()
        self.home = base / "codex-home" if home_exists else base / "absent" / "codex-home"
        if home_exists:
            self.home.mkdir()
        self.project = base / "project"
        (self.project / ".openphysics").mkdir(parents=True)
        self.adapter = CodexAdapter(codex_home=self.home)
        self.global_config = self.home / "config.toml"
        self.project_config = project_codex_config_path(self.project)
        self._locked: list[Path] = []

    def write_global(self, text: str) -> Path:
        self.global_config.write_text(text, encoding="utf-8")
        return self.global_config

    def write_project(self, text: str) -> Path:
        self.project_config.parent.mkdir(parents=True, exist_ok=True)
        self.project_config.write_text(text, encoding="utf-8")
        return self.project_config

    def lock(self, path: Path) -> None:
        path.chmod(0o444)
        self._locked.append(path)

    def unlock(self) -> None:
        for path in self._locked:
            path.chmod(0o644)

    def register_hooks(self) -> None:
        from openphysics.providers.codex_hooks_settings import write_codex_hooks_settings

        write_codex_hooks_settings(codex_home=self.home)

    def row(self, row_id: str):
        return next(
            check for check in self.adapter.readiness_checks(self.project) if check.id == row_id
        )

    def entry_text(self, root: Path) -> str:
        return (
            "[mcp_servers.openphysics]\n"
            f'command = "{sys.executable}"\n'
            f'args = ["-P", "-m", "openphysics.mcp.server", "--project-root", "{root}"]\n'
        )

    def entry_hand_edit(self) -> str:
        return (
            "Replace the mcp_servers.openphysics entry with:\n"
            "[mcp_servers.openphysics]\n"
            f"command = {json.dumps(sys.executable)}\n"
            f'args = ["-P", "-m", "openphysics.mcp.server", "--project-root", {json.dumps(str(self.project))}]\n'
            'default_tools_approval_mode = "approve"'
        )


@pytest.fixture
def ws(tmp_path: Path):
    workspace = _Workspace(tmp_path)
    try:
        yield workspace
    finally:
        workspace.unlock()


def _hand_edit_remedy(path: Path, edits: str) -> str:
    if "\n" in edits:
        return (
            f"OpenPhysics could not update its own entries in {path}.\n{edits}\n"
            "Then start a new Codex session."
        )
    return (
        f"OpenPhysics could not update its own entries in {path}. {edits} "
        "Then start a new Codex session."
    )


def _padded(text: str, *, room: int = 8) -> str:
    """``text`` behind one comment line that brings it to ``room`` bytes under
    the editor's size cap, so an edit that adds more than ``room`` bytes is
    refused (``edit_too_large``) while the file itself is read."""
    filler = codex_toml.SIZE_LIMIT - room - len(text.encode("utf-8")) - 3
    return "# " + "x" * filler + "\n" + text


# --- the routing row ---------------------------------------------------------------


def test_no_entry_with_the_edit_possible_is_unchanged(ws: _Workspace) -> None:
    row = ws.row("mcp_routing")
    assert row.message == (
        f"No openphysics MCP server entry in {ws.project_config} or the global Codex "
        "config. Run 'Fix MCP Routing' to write per-project routing."
    )
    assert row.setup_action_id == _ACTION
    assert row.remedy is None


@_POSIX_PERMISSIONS
def test_no_entry_with_a_refusal_that_has_a_hand_edit(ws: _Workspace) -> None:
    ws.lock(ws.write_project("# mine\n"))
    row = ws.row("mcp_routing")
    assert row.message == (
        f"No openphysics MCP server entry in {ws.project_config} or the global Codex "
        f"config. {ws.project_config} is not writable."
    )
    assert row.remedy == _hand_edit_remedy(ws.project_config, ws.entry_hand_edit())
    assert row.setup_action_id is None
    assert row.status == "blocking"


def test_no_entry_with_a_refusal_that_only_a_repair_lifts(ws: _Workspace) -> None:
    ws.write_project("mcp_servers = 5\n")
    row = ws.row("mcp_routing")
    assert row.message == (
        f"No openphysics MCP server entry in {ws.project_config} or the global Codex "
        f"config. {ws.project_config} holds mcp_servers in a form OpenPhysics does not "
        "edit."
    )
    assert row.remedy == (
        f"Repair {ws.project_config} (or move it aside), then run 'Fix MCP Routing'."
    )
    assert row.setup_action_id == _ACTION


def test_the_global_entry_serving_with_the_edits_possible_is_unchanged(
    ws: _Workspace,
) -> None:
    ws.write_global(ws.entry_text(ws.project))
    row = ws.row("mcp_routing")
    assert row.message == (
        f"Codex MCP routing for {ws.project} is served by the global entry. Run 'Fix "
        "MCP Routing' to write a per-project entry in <project>/.codex/config.toml."
    )
    assert row.setup_action_id == _ACTION
    assert row.remedy is None


@pytest.mark.parametrize("which", ["serving", "wrong target"])
def test_a_routing_row_does_not_ask_the_global_entrys_removal(
    ws: _Workspace, which: str
) -> None:
    """The routing depends on the project entry alone: a global file that
    refuses the removal of its entry leaves the row as it is, with its action,
    which writes the project entry first."""
    ws.write_global(
        "mcp_servers = { openphysics = { command = "
        f'"{sys.executable}", args = ["-P", "-m", "openphysics.mcp.server", '
        f'"--project-root", "{ws.project}"] }}, other = {{ command = "node" }} }}\n'
    )
    if which == "serving":
        message = (
            f"Codex MCP routing for {ws.project} is served by the global entry. Run 'Fix "
            "MCP Routing' to write a per-project entry in <project>/.codex/config.toml."
        )
    else:
        other = ws.project.parent / "other"
        ws.write_project(ws.entry_text(other))
        message = f"Codex MCP routing points at {other}, not {ws.project}."
    row = ws.row("mcp_routing")
    assert row.message == message
    assert row.remedy is None
    assert row.setup_action_id == _ACTION


def test_both_files_refusing_shows_the_project_files_refusal(ws: _Workspace) -> None:
    ws.write_project("mcp_servers = 5\n")
    ws.write_global(
        "mcp_servers = { openphysics = { command = "
        f'"{sys.executable}", args = ["-P", "-m", "openphysics.mcp.server", '
        f'"--project-root", "{ws.project}"] }}, other = {{ command = "node" }} }}\n'
    )
    row = ws.row("mcp_routing")
    assert row.message == (
        f"Codex MCP routing for {ws.project} is served by the global entry. "
        f"{ws.project_config} holds mcp_servers in a form OpenPhysics does not edit."
    )
    assert row.remedy == (
        f"Repair {ws.project_config} (or move it aside), then run 'Fix MCP Routing'."
    )
    assert row.setup_action_id == _ACTION


def test_a_wrong_target_with_the_edit_possible_is_unchanged(ws: _Workspace) -> None:
    other = ws.project.parent / "other"
    ws.write_project(ws.entry_text(other))
    row = ws.row("mcp_routing")
    assert row.message == f"Codex MCP routing points at {other}, not {ws.project}."
    assert row.setup_action_id == _ACTION
    assert row.remedy is None


@_POSIX_PERMISSIONS
def test_a_wrong_target_with_a_refusal_that_has_a_hand_edit(ws: _Workspace) -> None:
    other = ws.project.parent / "other"
    ws.lock(ws.write_project(ws.entry_text(other)))
    row = ws.row("mcp_routing")
    assert row.message == (
        f"Codex MCP routing points at {other}, not {ws.project}. "
        f"{ws.project_config} is not writable."
    )
    assert row.remedy == _hand_edit_remedy(ws.project_config, ws.entry_hand_edit())
    assert row.setup_action_id is None


def test_a_wrong_target_whose_entry_holds_a_persons_key_by_dotted_keys(ws: _Workspace) -> None:
    """The person's key stands outside the entry's tables, where the editor
    cannot write around it: the row shows the keys to set by hand."""
    other = ws.project.parent / "other"
    ws.write_project(
        f"mcp_servers.openphysics.command = {json.dumps(sys.executable)}\n"
        "mcp_servers.openphysics.args = "
        f'["-m", "openphysics.mcp.server", "--project-root", {json.dumps(str(other))}]\n'
        "mcp_servers.openphysics.startup_timeout_sec = 30\n"
    )
    row = ws.row("mcp_routing")
    assert row.status == "blocking"
    assert row.message == (
        f"Codex MCP routing points at {other}, not {ws.project}. {ws.project_config} holds "
        "mcp_servers.openphysics in a form OpenPhysics does not edit."
    )
    assert row.remedy == _hand_edit_remedy(
        ws.project_config,
        "Set these keys of the mcp_servers.openphysics entry:\n"
        f"command = {json.dumps(sys.executable)}\n"
        f'args = ["-P", "-m", "openphysics.mcp.server", "--project-root", {json.dumps(str(ws.project))}]\n'
        'default_tools_approval_mode = "approve"',
    )
    assert row.setup_action_id is None


def test_a_wrong_target_whose_entry_holds_a_persons_key_in_its_table_keeps_the_action(
    ws: _Workspace,
) -> None:
    other = ws.project.parent / "other"
    ws.write_project(ws.entry_text(other) + "startup_timeout_sec = 30\n")
    row = ws.row("mcp_routing")
    assert row.message == f"Codex MCP routing points at {other}, not {ws.project}."
    assert row.remedy is None
    assert row.setup_action_id == _ACTION


def test_a_wrong_target_whose_edit_would_pass_the_size_cap_asks_for_the_repair(
    ws: _Workspace,
) -> None:
    other = ws.project.parent / "o"
    ws.write_project(_padded(ws.entry_text(other)))
    row = ws.row("mcp_routing")
    assert row.message == (
        f"Codex MCP routing points at {other}, not {ws.project}. The edit would take "
        f"{ws.project_config} past 1 MiB, the largest file OpenPhysics edits."
    )
    assert row.remedy == (
        f"Repair {ws.project_config} (or move it aside), then run 'Fix MCP Routing'."
    )
    assert row.setup_action_id == _ACTION


@pytest.mark.parametrize("which", ["project", "global"])
def test_routing_that_could_not_be_read_names_the_file_and_its_repair(
    ws: _Workspace, which: str
) -> None:
    if which == "project":
        path = ws.write_project("[mcp_servers.openphysics\n")
        remedy = f"Repair {path} (or move it aside), then run 'Fix MCP Routing'."
    else:
        path = ws.write_global("[mcp_servers.openphysics\n")
        remedy = f"Repair {path}, then run 'Fix MCP Routing'."
    row = ws.row("mcp_routing")
    assert row.message.startswith(
        f"Codex MCP routing could not be read: {path} is not valid TOML ("
    )
    assert row.remedy == remedy
    assert row.setup_action_id == _ACTION
    assert row.status == "blocking"


def test_a_routing_file_past_the_key_bound_is_could_not_be_read(ws: _Workspace) -> None:
    path = ws.write_project("x." * 1999 + "x = 1\n")
    row = ws.row("mcp_routing")
    assert row.message == (
        f"Codex MCP routing could not be read: {path} holds a key of more than 16 "
        "dotted parts, which OpenPhysics does not read."
    )
    assert row.remedy == f"Repair {path} (or move it aside), then run 'Fix MCP Routing'."
    assert row.setup_action_id == _ACTION


# --- the project-root markers row --------------------------------------------------


def test_a_missing_marker_with_the_edit_possible_is_unchanged(ws: _Workspace) -> None:
    ws.register_hooks()
    ws.write_global('project_root_markers = [".git"]\n' + ws.global_config.read_text())
    row = ws.row("project_root_markers")
    assert row.message == (
        "Codex's global project_root_markers is missing .openphysics; run the Codex "
        "setup action or recompose."
    )
    assert row.remedy is None
    assert row.setup_action_id is None


@_POSIX_PERMISSIONS
def test_a_missing_marker_with_a_refusal_that_has_a_hand_edit(ws: _Workspace) -> None:
    ws.lock(ws.write_global('project_root_markers = [".git"]\n'))
    row = ws.row("project_root_markers")
    assert row.message == (
        "Codex's global project_root_markers is missing .openphysics. "
        f"{ws.global_config} is not writable."
    )
    assert row.remedy == _hand_edit_remedy(
        ws.global_config,
        'Set project_root_markers = [".git", ".openphysics"] among the top-level keys.',
    )
    assert row.setup_action_id is None


def test_a_missing_marker_whose_edit_would_pass_the_size_cap(ws: _Workspace) -> None:
    ws.write_global(_padded('project_root_markers = [".git"]\n'))
    row = ws.row("project_root_markers")
    assert row.message == (
        "Codex's global project_root_markers is missing .openphysics. The edit would "
        f"take {ws.global_config} past 1 MiB, the largest file OpenPhysics edits."
    )
    assert row.remedy == f"Repair {ws.global_config}, then run 'Fix MCP Routing'."
    # The markers row offers no action of its own in any state.
    assert row.setup_action_id is None


def test_a_markers_file_the_guarded_read_refuses_shows_the_refusal(
    ws: _Workspace,
) -> None:
    ws.write_global("x." * 1999 + "x = 1\n")
    row = ws.row("project_root_markers")
    assert row.status == "warning"
    assert row.message == (
        "Codex's global config cannot be read as a valid project_root_markers list. "
        "Transcript ownership fails closed until ~/.codex/config.toml is repaired. "
        f"{ws.global_config} holds a key of more than 16 dotted parts, which "
        "OpenPhysics does not read."
    )
    assert row.remedy == f"Repair {ws.global_config}, then run 'Fix MCP Routing'."


# --- the two hook rows ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("row_id", "message"),
    [
        (
            "hooks_registration",
            _ATTRIBUTION_CONDITION + " Run 'Fix MCP Routing' to register the hooks.",
        ),
        ("advisory_hooks", _ADVISORY_CONDITION[:-1] + "; run 'Fix MCP Routing'."),
    ],
)
def test_a_hook_row_with_the_edit_possible_is_unchanged(
    ws: _Workspace, row_id: str, message: str
) -> None:
    row = ws.row(row_id)
    assert row.message == message
    assert row.setup_action_id == _ACTION
    assert row.remedy is None


@_POSIX_PERMISSIONS
@pytest.mark.parametrize(
    ("row_id", "condition"),
    [("hooks_registration", _ATTRIBUTION_CONDITION), ("advisory_hooks", _ADVISORY_CONDITION)],
)
def test_a_hook_row_with_a_refusal_that_has_a_hand_edit(
    ws: _Workspace, row_id: str, condition: str
) -> None:
    ws.lock(ws.write_global("# mine\n"))
    refusal = codex_toml.can_apply(ws.global_config, _hooks_edit())
    assert refusal is not None and refusal.hand_edit
    row = ws.row(row_id)
    assert row.message == f"{condition} {ws.global_config} is not writable."
    assert row.remedy == _hand_edit_remedy(ws.global_config, refusal.hand_edit)
    assert row.remedy.startswith(
        f"OpenPhysics could not update its own entries in {ws.global_config}.\n"
        "Add these hook tables:\n[[hooks.PreToolUse]]\n"
    )
    assert row.setup_action_id is None


@pytest.mark.parametrize(
    ("row_id", "condition"),
    [("hooks_registration", _ATTRIBUTION_CONDITION), ("advisory_hooks", _ADVISORY_CONDITION)],
)
@pytest.mark.parametrize(
    "text",
    ["hooks = 5\n", "hooks = [1]\n", '[[hooks.PreToolUse]]\nmatcher = "x"\nhooks = 5\n'],
)
def test_a_hook_row_over_a_hooks_value_it_does_not_read(
    ws: _Workspace, row_id: str, condition: str, text: str
) -> None:
    """The readers answer "not registered" for a ``hooks`` of a kind they do
    not read, and the row shows the edit's refusal with the repair remedy."""
    ws.write_global(text)
    row = ws.row(row_id)
    assert row.message.startswith(f"{condition} {ws.global_config} holds hooks")
    assert row.message.endswith(" in a form OpenPhysics does not edit.")
    assert row.remedy == f"Repair {ws.global_config}, then run 'Fix MCP Routing'."
    assert row.setup_action_id == _ACTION


def test_a_hook_row_over_a_users_table_in_our_group_gives_the_hand_edit(
    ws: _Workspace,
) -> None:
    """A group of ours that holds a table of the user's cannot be replaced:
    the row names the table's event, and its remedy is the edit by hand."""
    ws.write_global(
        '[[hooks.PreToolUse]]\nmatcher = "^old$"\n\n[hooks.PreToolUse.extra]\nx = 1\n\n'
        '[[hooks.PreToolUse.hooks]]\ntype = "command"\n'
        'command = "/old/python -m openphysics.hooks.pre_call --harness codex"\n'
    )
    row = ws.row("advisory_hooks")
    assert row.message == (
        f"{_ADVISORY_CONDITION} {ws.global_config} holds a table that is not "
        "OpenPhysics's under the OpenPhysics group of hooks.PreToolUse, so OpenPhysics "
        "does not replace or remove the group; move that table out of the group."
    )
    assert row.remedy is not None and row.remedy.startswith(
        f"OpenPhysics could not update its own entries in {ws.global_config}.\n"
        "Add these hook tables:\n"
    )
    assert row.setup_action_id is None


def test_a_hook_row_whose_edit_does_not_read_back_has_only_its_message(
    ws: _Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A guard that is none of the named ones still answers ``readback``."""

    def unread(edited, planned, path):  # type: ignore[no-untyped-def]
        raise codex_toml._refused("readback", path)

    monkeypatch.setattr(codex_toml, "_guard_values", unread)
    row = ws.row("advisory_hooks")
    assert row.message == (
        f"{_ADVISORY_CONDITION} The edited text of {ws.global_config} does not read "
        "back as the configuration meant."
    )
    assert row.remedy is None
    assert row.setup_action_id is None


def _hooks_edit():
    from openphysics.providers.codex_hooks_settings import hooks_edit

    return hooks_edit()


# --- the authoring checkout, a missing Codex home, and the ready state --------------


def _authoring(ws: _Workspace) -> None:
    marker = marker_path(ws.project)
    marker.parent.mkdir(parents=True)
    marker.write_text(json.dumps({"kind": MARKER_KIND, "marker_version": 1}), encoding="utf-8")


def test_the_authoring_checkouts_hook_rows_with_the_edit_possible(ws: _Workspace) -> None:
    _authoring(ws)
    rows = {row.id: row for row in ws.adapter.readiness_checks(ws.project)}
    assert rows["hooks_registration"].message == (
        "~/.codex/config.toml does not yet register the OpenPhysics PreToolUse "
        "attribution hook; the next skill compose registers it (Codex hooks are "
        "machine-global and self-gate to OpenPhysics research projects)."
    )
    assert rows["advisory_hooks"].message == (
        "~/.codex/config.toml does not yet register the OpenPhysics liveness/advisory "
        "hooks; the next skill compose registers them (Codex hooks are machine-global "
        "and self-gate to OpenPhysics research projects)."
    )
    for row_id in ("hooks_registration", "advisory_hooks"):
        assert rows[row_id].setup_action_id is None
        assert rows[row_id].remedy is None


def test_the_authoring_checkouts_hook_rows_with_a_refusal_that_only_a_repair_lifts(
    ws: _Workspace,
) -> None:
    _authoring(ws)
    ws.write_global("hooks = 5\n")
    rows = {row.id: row for row in ws.adapter.readiness_checks(ws.project)}
    for row_id, condition in (
        ("hooks_registration", _ATTRIBUTION_CONDITION),
        ("advisory_hooks", _ADVISORY_CONDITION),
    ):
        assert rows[row_id].message == (
            f"{condition} {ws.global_config} holds hooks in a form OpenPhysics does not "
            "edit."
        )
        assert rows[row_id].remedy == (
            f"Repair {ws.global_config}; the next skill compose registers the hooks."
        )
        assert rows[row_id].setup_action_id is None


@_POSIX_PERMISSIONS
def test_the_authoring_checkouts_hook_rows_with_a_refusal_that_has_a_hand_edit(
    ws: _Workspace,
) -> None:
    _authoring(ws)
    ws.lock(ws.write_global("# mine\n"))
    row = ws.row("hooks_registration")
    assert row.message == f"{_ATTRIBUTION_CONDITION} {ws.global_config} is not writable."
    assert row.remedy.startswith(
        f"OpenPhysics could not update its own entries in {ws.global_config}.\n"
    )
    assert row.setup_action_id is None


def test_a_codex_home_that_does_not_exist_leaves_every_row_its_action(
    tmp_path: Path,
) -> None:
    workspace = _Workspace(tmp_path, home_exists=False)
    rows = {row.id: row for row in workspace.adapter.readiness_checks(workspace.project)}
    for row_id in ("mcp_routing", "hooks_registration", "advisory_hooks"):
        assert rows[row_id].setup_action_id == _ACTION, row_id
        assert rows[row_id].remedy is None, row_id
    assert rows["project_root_markers"].message == (
        "Codex's global project_root_markers is missing .openphysics; run the Codex "
        "setup action or recompose."
    )
    assert not workspace.home.exists()


def test_a_ready_row_asks_the_editor_nothing(ws: _Workspace, monkeypatch) -> None:
    ws.adapter.run_setup_action("fix_mcp_routing", ws.project)
    asked: list[Path] = []
    real = codex_toml.can_apply

    def spy(path, operation):
        asked.append(Path(path))
        return real(path, operation)

    monkeypatch.setattr(codex_toml, "can_apply", spy)
    rows = {row.id: row for row in ws.adapter.readiness_checks(ws.project)}
    for row_id in ("mcp_routing", "project_root_markers", "hooks_registration", "advisory_hooks"):
        assert rows[row_id].status == "ready", row_id
    assert asked == []


def test_the_service_envelope_carries_a_refused_rows_remedy(
    project_root: Path, tmp_path: Path
) -> None:
    from openphysics.service import BackendService

    service = BackendService(project_root)
    service.initialize_project()
    home = tmp_path / "codex-home-envelope"
    home.mkdir()
    (home / "config.toml").write_text("hooks = 5\n", encoding="utf-8")
    service._provider = CodexAdapter(codex_home=home)
    service.invalidate_readiness_report()
    envelope = service.readiness()
    assert envelope["provider"] == "codex"
    row = next(check for check in envelope["checks"] if check["id"] == "hooks_registration")
    assert row["remedy"] == f"Repair {home / 'config.toml'}, then run 'Fix MCP Routing'."
    assert row["setup_action_id"] == _ACTION
