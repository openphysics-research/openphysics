"""The seams around the Codex TOML editor: the reads beside its guarded read,
the file identities of the two configs, and the values a reader meets.

The project's ``.codex/config.toml`` and the machine-global ``config.toml``
are read through the editor's guarded read and written through its
operations. What sits beside that: a value of a kind a reader does not expect
(a TOML date where a string is meant), a ``--project-root`` the platform cannot
resolve, the two configs being one file, a project config that is a link,
which is edited where it leads, a global entry of that name that is the
user's.
None of them raises out of a caller, and each is told apart where it matters.
"""

from __future__ import annotations

import copy
import errno
import os
import tomllib
from pathlib import Path
from typing import Any, Callable

import pytest

from openphysics.adapters import generate as gen
from openphysics.errors import OpenPhysicsError
from openphysics.project import DEFAULT_CONFIG, ProjectPaths
from openphysics.providers import _harness_files, _retire, codex_toml
from openphysics.providers.codex import CodexAdapter
from openphysics.providers.codex_global_config import (
    ensure_project_root_markers,
    load_project_root_markers,
)
from openphysics.providers.codex_hooks_settings import (
    advisory_hooks_registered,
    hooks_trust_breakdown,
    hooks_trust_state,
    pre_call_hook_registered,
    write_codex_hooks_settings,
)
from openphysics.providers.codex_paths import project_codex_config_path

_ACTION = "codex.fix_mcp_routing"
_OURS = "/py -m openphysics.hooks.pre_call --harness codex"
_SERVER = '"-m", "openphysics.mcp.server"'


class _Workspace:
    def __init__(self, tmp_path: Path, monkeypatch, *, home: Path | None = None) -> None:
        base = tmp_path.resolve()
        self.base = base
        self.project = base / "project"
        (self.project / ".openphysics").mkdir(parents=True)
        self.home = home if home is not None else base / "codex-home"
        if home is None:
            self.home.mkdir()
        monkeypatch.setenv("CODEX_HOME", str(self.home))
        self.adapter = CodexAdapter(codex_home=self.home)
        self.global_config = self.home / "config.toml"
        self.project_config = project_codex_config_path(self.project)

    def write(self, which: str, text: str) -> Path:
        path = self.global_config if which == "global" else self.project_config
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def rows(self) -> dict[str, Any]:
        return {row.id: row for row in self.adapter.readiness_checks(self.project)}

    def entry(self, root: Path | str, command: str = "python") -> str:
        return (
            f'[mcp_servers.openphysics]\ncommand = "{command}"\n'
            f'args = [{_SERVER}, "--project-root", "{root}"]\n'
        )


@pytest.fixture(scope="module")
def compositions() -> dict[str, Any]:
    config = copy.deepcopy(DEFAULT_CONFIG)
    return gen._compose_for_harnesses(
        staff=[m for m in config["staff"] if m.get("slot") == "main"],
        capabilities=config["capabilities"],
        harnesses=("codex",),
        compose_state=None,
    )


def _render(
    ws: _Workspace, compositions: dict[str, Any], *, require_ok: bool = True
) -> dict[str, Any]:
    result = gen._render_compositions(
        ws.project, harnesses=("codex",), compositions=compositions
    )
    if require_ok:
        assert result.ok, result.per_harness["codex"].diagnostics
    return {target.target_id: target for target in result.per_harness["codex"].targets}


def _run_action(ws: _Workspace):
    """The action's result, or ``None`` where it raised the refusals it kept;
    any other exception fails the test."""
    try:
        return ws.adapter.run_setup_action("fix_mcp_routing", ws.project)
    except OpenPhysicsError as exc:
        assert type(exc) is OpenPhysicsError, repr(exc)
        return None


def _every_caller(
    ws: _Workspace, compositions: dict[str, Any], *, render_ok: bool = True
) -> None:
    """The readiness pass, the standalone readers, the render, the action and
    the retire pass: none raises anything but what it documents. Where
    ``render_ok`` is false the render may fail as a harness diagnostic: the
    skill and agent files of an adapter are written where no Codex config
    edit decides, and a write the file system refuses there still fails the
    harness's render."""
    rows = ws.rows()
    assert {"mcp_routing", "project_root_markers", "hooks_registration"} <= set(rows)
    pre_call_hook_registered(codex_home=ws.home)
    advisory_hooks_registered(codex_home=ws.home)
    assert hooks_trust_state(codex_home=ws.home) in {"trusted", "untrusted", "unknown"}
    hooks_trust_breakdown(codex_home=ws.home)
    ws.adapter.hooks_trust_breakdown()
    ws.adapter.hook_firing_surface(ws.project)
    try:
        load_project_root_markers(codex_home=ws.home)
    except (ValueError, codex_toml.CodexTomlRefused):
        pass  # fails closed, as documented
    ws.adapter.discover_transcripts(ws.project)
    _render(ws, compositions, require_ok=render_ok)
    _run_action(ws)
    _retire.retire_previous_harness(ws.project, incoming=_retire.CLAUDE_CODE)
    ws.rows()


# --- value kinds at every place a reader or a row reads ----------------------------

_KINDS = {
    "date": "1979-05-27",
    "time": "07:32:00",
    "datetime": "1979-05-27T07:32:00Z",
    "number": "5",
    "boolean": "true",
    "table": "{ a = 1 }",
    "array": "[1, 2]",
}

_STATE = (
    '\n[hooks.state."/x/config.toml:pre_tool_use:0:0"]\n'
    'trusted_hash = "sha256:00"\n'
)


def _handler(**fields: str) -> str:
    values = {"type": '"command"', "command": f'"{_OURS}"', **fields}
    lines = "".join(f"{key} = {value}\n" for key, value in values.items())
    return '[[hooks.PreToolUse]]\nmatcher = "x"\n\n[[hooks.PreToolUse.hooks]]\n' + lines


_POSITIONS: dict[str, Callable[[str], str]] = {
    "hooks": lambda v: f"hooks = {v}\n",
    "an event": lambda v: f"[hooks]\nPreToolUse = {v}\n",
    "a group": lambda v: f"[hooks]\nPreToolUse = [{v}]\n",
    "matcher": lambda v: (
        f"[[hooks.PreToolUse]]\nmatcher = {v}\n\n[[hooks.PreToolUse.hooks]]\n"
        f'type = "command"\ncommand = "{_OURS}"\n' + _STATE
    ),
    "a group's hooks": lambda v: f'[[hooks.PreToolUse]]\nmatcher = "x"\nhooks = {v}\n',
    "a handler": lambda v: f'[[hooks.PreToolUse]]\nmatcher = "x"\nhooks = [{v}]\n',
    "type": lambda v: _handler(type=v) + _STATE,
    "command": lambda v: _handler(command=v) + _STATE,
    "statusMessage": lambda v: _handler(statusMessage=v) + _STATE,
    "mcp_servers": lambda v: f"mcp_servers = {v}\n",
    "the entry": lambda v: f"[mcp_servers]\nopenphysics = {v}\n",
    "the entry's command": lambda v: (
        f"[mcp_servers.openphysics]\ncommand = {v}\nargs = [{_SERVER}]\n"
    ),
    "args": lambda v: f'[mcp_servers.openphysics]\ncommand = "python"\nargs = {v}\n',
    "an argument": lambda v: (
        f'[mcp_servers.openphysics]\ncommand = "python"\n'
        f'args = [{_SERVER}, "--project-root", {v}]\n'
    ),
    "env": lambda v: f'[mcp_servers.openphysics]\ncommand = "python"\nenv = {v}\n',
    "the env's project root": lambda v: (
        f'[mcp_servers.openphysics]\ncommand = "python"\n'
        f"env = {{ OPENPHYSICS_PROJECT_ROOT = {v} }}\n"
    ),
    "project_root_markers": lambda v: f"project_root_markers = {v}\n",
    "a marker": lambda v: f'project_root_markers = [".git", {v}]\n',
}


@pytest.mark.parametrize("which", ["global", "project"])
@pytest.mark.parametrize("kind", sorted(_KINDS))
@pytest.mark.parametrize("position", sorted(_POSITIONS))
def test_a_value_of_any_kind_anywhere_raises_out_of_no_caller(
    tmp_path: Path, monkeypatch, compositions, position: str, kind: str, which: str
) -> None:
    ws = _Workspace(tmp_path, monkeypatch)
    text = _POSITIONS[position](_KINDS[kind])
    tomllib.loads(text)  # a small, valid TOML document
    ws.write(which, text)
    _every_caller(ws, compositions)


@pytest.mark.parametrize("field", ["matcher", "statusMessage"])
@pytest.mark.parametrize("kind", ["date", "time", "datetime", "table"])
def test_a_handler_the_trust_readers_cannot_hash_is_one_they_cannot_assess(
    tmp_path: Path, monkeypatch, field: str, kind: str
) -> None:
    ws = _Workspace(tmp_path, monkeypatch)
    ws.write("global", _POSITIONS[field](_KINDS[kind]))

    assert hooks_trust_state(codex_home=ws.home) == "unknown"
    assert hooks_trust_breakdown(codex_home=ws.home) == {
        "registered": True,
        "approved": 0,
        "total": 1,
        "verdict": "unknown",
    }
    assert ws.adapter.hooks_trust_breakdown()["verdict"] == "unknown"


# --- a --project-root the platform cannot resolve ----------------------------------


@pytest.mark.parametrize("which", ["global", "project"])
@pytest.mark.parametrize(
    ("entry", "target"),
    [
        (f'command = "python"\nargs = [{_SERVER}, "--project-root", "\\u0000"]\n', None),
        (
            f'command = "python"\nargs = [{_SERVER}, "--project-root=~nosuchuser-op/x"]\n',
            "~nosuchuser-op/x",
        ),
        (
            'command = "python"\nenv = { OPENPHYSICS_PROJECT_ROOT = "~nosuchuser-op/x" }\n',
            "~nosuchuser-op/x",
        ),
    ],
)
def test_wrong_or_unresolvable_project_roots_block_routing(
    tmp_path: Path, monkeypatch, entry: str, target: str | None, which: str
) -> None:
    monkeypatch.chdir(tmp_path)
    ws = _Workspace(tmp_path, monkeypatch)
    ws.write(which, "[mcp_servers.openphysics]\n" + entry)

    rows = ws.rows()

    expected = f"The {which} openphysics MCP entry has no complete project-root target."
    if target is not None:
        expected = f"Codex MCP routing points at {ws.base / target}, not {ws.project}."
    assert rows["mcp_routing"].status == "blocking"
    assert rows["mcp_routing"].message == expected
    assert rows["mcp_routing"].setup_action_id == _ACTION
    assert {"project_root_markers", "root_guidance", "hooks_registration"} <= set(rows)


# --- no file is read beside the guarded read ------------------------------------------


def test_a_global_file_over_the_cap_is_never_read_whole(
    tmp_path: Path, monkeypatch, compositions
) -> None:
    ws = _Workspace(tmp_path, monkeypatch)
    with open(ws.global_config, "wb") as handle:
        handle.truncate(codex_toml.SIZE_LIMIT * 4)
    read: list[Path] = []
    real = Path.read_bytes
    real_module_read = _harness_files.read_bytes

    def spy(self: Path) -> bytes:
        read.append(Path(self))
        return real(self)

    def module_spy(target: Path) -> bytes | _harness_files.Cannot:
        read.append(Path(target))
        return real_module_read(target)

    monkeypatch.setattr(Path, "read_bytes", spy)
    # Every whole read of a harness file goes through the harness-file module.
    monkeypatch.setattr(_harness_files, "read_bytes", module_spy)
    composition = compositions["codex"]

    targets = {
        target.target_id: target
        for target in ws.adapter.render_skill_artifacts(
            list(composition.bundles),
            ProjectPaths(ws.project),
            canon_body=composition.canon_body,
        )
    }
    result = _run_action(ws)

    assert result is None
    assert targets["codex.hooks_settings"].write_policy == "manual"
    assert ws.global_config not in read
    assert ws.global_config.stat().st_size == codex_toml.SIZE_LIMIT * 4
    # The regeneration hashes the target's destination in pieces.
    assert _render(ws, compositions)["codex.hooks_settings"].write_policy == "manual"
    assert ws.global_config not in read


# --- one file playing both configs -------------------------------------------------


def test_one_file_for_both_configs_keeps_the_entry_the_action_wrote(
    tmp_path: Path, monkeypatch, compositions
) -> None:
    project_codex = (tmp_path.resolve() / "project" / ".codex")
    project_codex.mkdir(parents=True)
    ws = _Workspace(tmp_path, monkeypatch, home=project_codex)
    assert ws.global_config == ws.project_config
    assert ws.rows()["mcp_routing"].setup_action_id == _ACTION

    result = ws.adapter.run_setup_action("fix_mcp_routing", ws.project)

    parsed = tomllib.loads(ws.project_config.read_text(encoding="utf-8"))
    assert parsed["mcp_servers"]["openphysics"]["args"][-1] == str(ws.project)
    assert pre_call_hook_registered(codex_home=ws.home)
    assert result.changed_files == [ws.project_config]
    assert ws.rows()["mcp_routing"].status == "ready"
    _every_caller(ws, compositions)


def test_a_project_config_linked_to_the_global_one_keeps_the_entry_the_action_wrote(
    tmp_path: Path, monkeypatch
) -> None:
    """The project config a link to the global one: the two are one file, so
    the entry is written there and the global entry is not removed from it."""
    ws = _Workspace(tmp_path, monkeypatch)
    ws.global_config.write_text(ws.entry("/elsewhere"), encoding="utf-8")
    ws.project_config.parent.mkdir()
    ws.project_config.symlink_to(ws.global_config)

    result = ws.adapter.run_setup_action("fix_mcp_routing", ws.project)

    assert ws.project_config.is_symlink()
    parsed = tomllib.loads(ws.global_config.read_text(encoding="utf-8"))
    assert parsed["mcp_servers"]["openphysics"]["args"][-1] == str(ws.project)
    assert pre_call_hook_registered(codex_home=ws.home)
    assert result.changed_files == [ws.project_config]
    assert ws.rows()["mcp_routing"].status == "ready"


# --- a project config that is a link ----------------------------------------------------


@pytest.fixture
def outside(tmp_path: Path) -> Path:
    directory = tmp_path.resolve() / "outside"
    directory.mkdir()
    return directory


def _routed_through(ws: _Workspace, compositions: dict[str, Any], written: Path) -> None:
    """The compose, the action and the rows over a project config reached
    through a link: the entry lands in ``written``, the hooks are registered,
    the row is ready and the action succeeds."""
    target = _render(ws, compositions)["codex.project_mcp_routing"]
    assert target.write_policy != "manual"
    ws.adapter.run_setup_action("fix_mcp_routing", ws.project)
    parsed = tomllib.loads(written.read_text(encoding="utf-8"))
    assert parsed["mcp_servers"]["openphysics"]["args"][-1] == str(ws.project)
    assert pre_call_hook_registered(codex_home=ws.home)
    assert ws.rows()["mcp_routing"].status == "ready"


def test_a_project_config_linked_out_of_the_project_is_edited_where_it_leads(
    tmp_path: Path, monkeypatch, compositions, outside: Path
) -> None:
    ws = _Workspace(tmp_path, monkeypatch)
    other = outside / "other-tool.toml"
    other.write_text('[profiles.mine]\nmodel = "o"\n', encoding="utf-8")
    ws.project_config.parent.mkdir()
    ws.project_config.symlink_to(other)

    _routed_through(ws, compositions, other)

    assert ws.project_config.is_symlink()
    assert other.read_text(encoding="utf-8").startswith('[profiles.mine]\nmodel = "o"\n')


def test_a_dangling_project_config_link_creates_the_file_it_leads_to(
    tmp_path: Path, monkeypatch, compositions, outside: Path
) -> None:
    ws = _Workspace(tmp_path, monkeypatch)
    target = outside / "missing.toml"
    ws.project_config.parent.mkdir()
    ws.project_config.symlink_to(target)

    _routed_through(ws, compositions, target)

    assert ws.project_config.is_symlink()


def test_a_dangling_project_config_link_into_a_missing_directory_creates_it(
    tmp_path: Path, monkeypatch, compositions, outside: Path
) -> None:
    """The editor creates a missing parent directory, as it does for the
    project's own ``.codex``."""
    ws = _Workspace(tmp_path, monkeypatch)
    target = outside / "not-yet" / "config.toml"
    ws.project_config.parent.mkdir()
    ws.project_config.symlink_to(target)

    _routed_through(ws, compositions, target)

    assert ws.project_config.is_symlink()


@pytest.mark.parametrize("at", ["the file", "the .codex directory"])
def test_the_routing_row_over_a_link_is_the_row_over_the_file_in_place(
    tmp_path: Path, monkeypatch, outside: Path, at: str
) -> None:
    """Before anything is written: the routing row over a project config that
    is a link, or that sits in a ``.codex`` that is one, is the row over the
    same file in place, the action offered and no refusal in it."""
    ws = _Workspace(tmp_path, monkeypatch)
    ws.write("project", '[profiles.mine]\nmodel = "o"\n')
    in_place = ws.rows()["mcp_routing"]
    if at == "the file":
        other = outside / "other-tool.toml"
        ws.project_config.rename(other)
        ws.project_config.symlink_to(other)
    else:
        codex = ws.project / ".codex"
        codex.rename(outside / "codex")
        codex.symlink_to(outside / "codex")

    linked = ws.rows()["mcp_routing"]

    assert (linked.status, linked.message, linked.remedy, linked.setup_action_id) == (
        in_place.status,
        in_place.message,
        in_place.remedy,
        in_place.setup_action_id,
    )
    assert linked.setup_action_id == _ACTION
    assert "could not" not in linked.message


@pytest.mark.parametrize("where", ["outside", "inside"])
def test_a_codex_directory_that_is_a_link_is_written_where_it_leads(
    tmp_path: Path, monkeypatch, compositions, outside: Path, where: str
) -> None:
    ws = _Workspace(tmp_path, monkeypatch)
    real = outside if where == "outside" else ws.project / "real-codex"
    real.mkdir(exist_ok=True)
    (ws.project / ".codex").symlink_to(real)

    _routed_through(ws, compositions, real / "config.toml")

    assert (ws.project / ".codex").is_symlink()


# --- file shapes ----------------------------------------------------------------------


def _shape(ws: _Workspace, shape: str, which: str, outside: Path) -> None:
    path = ws.global_config if which == "global" else ws.project_config
    if shape == "the config a directory":
        path.mkdir(parents=True)
    elif shape == "its directory a file":
        if which == "global":
            ws.home.rmdir()
            ws.home.write_text("x", encoding="utf-8")
        else:
            path.parent.write_text("x", encoding="utf-8")
    elif shape == "a dangling link":
        path.parent.mkdir(parents=True, exist_ok=True)
        path.symlink_to(outside / "missing.toml")
    elif shape == "a link out of the project":
        (outside / "linked.toml").write_text('model = "o"\n', encoding="utf-8")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.symlink_to(outside / "linked.toml")


@pytest.mark.parametrize("which", ["global", "project"])
@pytest.mark.parametrize(
    "shape",
    ["the config a directory", "its directory a file", "a dangling link", "a link out of the project"],
)
def test_a_file_shape_raises_out_of_no_caller(
    tmp_path: Path, monkeypatch, compositions, outside: Path, shape: str, which: str
) -> None:
    ws = _Workspace(tmp_path, monkeypatch)
    _shape(ws, shape, which, outside)
    _every_caller(
        ws,
        compositions,
        render_ok=not (shape == "its directory a file" and which == "project"),
    )


# --- the global entry is removed by its marker ---------------------------------------


def test_a_users_global_entry_of_that_name_stays(tmp_path: Path, monkeypatch) -> None:
    ws = _Workspace(tmp_path, monkeypatch)
    user = '[mcp_servers.openphysics]\ncommand = "node"\nargs = ["server.js"]\n'
    ws.global_config.write_text(user, encoding="utf-8")
    assert ws.rows()["mcp_routing"].message == (
        "The global openphysics MCP entry has no complete project-root target."
    )

    result = ws.adapter.run_setup_action("fix_mcp_routing", ws.project)

    assert tomllib.loads(ws.global_config.read_text(encoding="utf-8"))["mcp_servers"] == {
        "openphysics": {"command": "node", "args": ["server.js"]}
    }
    assert result.message.startswith(
        f"Wrote per-project Codex MCP routing to {ws.project_config} "
    )
    assert ws.rows()["mcp_routing"].status == "ready"


def test_a_global_entry_of_ours_goes(tmp_path: Path, monkeypatch) -> None:
    ws = _Workspace(tmp_path, monkeypatch)
    ws.global_config.write_text(ws.entry(ws.project), encoding="utf-8")
    assert ws.rows()["mcp_routing"].status == "warning"

    ws.adapter.run_setup_action("fix_mcp_routing", ws.project)

    assert "mcp_servers" not in tomllib.loads(ws.global_config.read_text(encoding="utf-8"))


# --- one dry run per pass, and no readback logged from a row --------------------------


class _Recorder:
    def __init__(self) -> None:
        self.events: list[str] = []

    def warning(self, component: str, event: str, message: str, **_kwargs: Any) -> bool:
        self.events.append(event)
        return True

    def __getattr__(self, name: str):
        return lambda *args, **kwargs: True


def test_the_two_hook_rows_share_one_dry_run_in_a_pass(tmp_path: Path, monkeypatch) -> None:
    ws = _Workspace(tmp_path, monkeypatch)
    asked: list[Path] = []
    real = codex_toml.can_apply

    def spy(path, operation):
        asked.append(Path(path))
        return real(path, operation)

    monkeypatch.setattr(codex_toml, "can_apply", spy)
    for _pass in range(2):
        rows = ws.rows()
        assert rows["hooks_registration"].status == "blocking"
        assert rows["advisory_hooks"].status == "warning"
    assert asked.count(ws.global_config) == 4  # markers and hooks, once each a pass


def _unread_hooks(monkeypatch) -> None:
    """The values guard refuses every edit of the hook tables, as a guard
    none of the named refusals stands for does."""
    real = codex_toml._guard_values

    def unread(edited, planned, path):  # type: ignore[no-untyped-def]
        if "hooks" in planned.intended:
            raise codex_toml._refused("readback", path)
        return real(edited, planned, path)

    monkeypatch.setattr(codex_toml, "_guard_values", unread)


def test_a_readback_is_logged_where_the_edit_is_attempted_not_by_a_row(
    tmp_path: Path, monkeypatch, compositions
) -> None:
    ws = _Workspace(tmp_path, monkeypatch)
    _unread_hooks(monkeypatch)
    recorder = _Recorder()
    monkeypatch.setattr(CodexAdapter, "_logger", lambda self: recorder)

    rows = ws.rows()
    assert rows["advisory_hooks"].message.endswith(
        "The edited text of " f"{ws.global_config} does not read back as the configuration meant."
    )
    assert recorder.events == []

    _render(ws, compositions)
    assert "hooks_settings_not_written" in recorder.events
    _run_action(ws)
    assert "codex_config_readback" in recorder.events


# --- discovery fails closed over a markers file it cannot read -----------------------


@pytest.mark.parametrize(
    "data",
    [
        b"\xef\xbb\xbfproject_root_markers = ['.git']\n",
        b"project_root_markers = ['\xe9']\n",
        ("x." * 1999 + "x = 1\n").encode(),
        b"project_root_markers = [\n",
    ],
)
def test_discovery_fails_closed_over_a_markers_file_the_guarded_read_refuses(
    tmp_path: Path, monkeypatch, data: bytes
) -> None:
    ws = _Workspace(tmp_path, monkeypatch)
    ws.global_config.write_bytes(data)
    with pytest.raises(codex_toml.CodexTomlRefused):
        load_project_root_markers(codex_home=ws.home)

    discovery = ws.adapter.discover_transcripts(ws.project)

    assert discovery.complete is False


def test_discovery_over_a_readable_markers_file_is_complete(
    tmp_path: Path, monkeypatch
) -> None:
    ws = _Workspace(tmp_path, monkeypatch)
    ws.global_config.write_text('project_root_markers = [".git"]\n', encoding="utf-8")
    assert ws.adapter.discover_transcripts(ws.project).complete is True


def test_the_writers_answer_whether_they_wrote(tmp_path: Path, monkeypatch) -> None:
    ws = _Workspace(tmp_path, monkeypatch)
    assert ensure_project_root_markers(codex_home=ws.home) == (ws.global_config, True)
    assert ensure_project_root_markers(codex_home=ws.home) == (ws.global_config, False)
    first = write_codex_hooks_settings(codex_home=ws.home)
    assert write_codex_hooks_settings(codex_home=ws.home) == first


# --- the paths a message names stand as given ------------------------------------------


def test_a_relative_codex_home_is_named_as_given(tmp_path: Path, monkeypatch) -> None:
    """Every refusal message but a ``readback`` begins with the path it names,
    which is never capitalised."""
    monkeypatch.chdir(tmp_path)
    ws = _Workspace(tmp_path, monkeypatch)
    home = Path("relhome")
    home.mkdir()
    (home / "config.toml").write_text("[hooks\n", encoding="utf-8")
    adapter = CodexAdapter(codex_home=home)
    rows = {row.id: row for row in adapter.readiness_checks(ws.project)}

    assert "repaired. relhome/config.toml is not valid TOML (" in rows["project_root_markers"].message
    assert rows["project_root_markers"].remedy == "Repair relhome/config.toml, then run 'Fix MCP Routing'."
    assert "refused. relhome/config.toml is not valid TOML (" in rows["hooks_registration"].message
    with pytest.raises(OpenPhysicsError) as raised:
        adapter.run_setup_action("fix_mcp_routing", ws.project)
    assert str(raised.value).startswith("relhome/config.toml is not valid TOML (")
    assert "Relhome" not in str(raised.value)


# --- an explicit --project-root decides before the environment --------------------------


@pytest.mark.parametrize("which", ["global", "project"])
@pytest.mark.parametrize(
    ("args", "target"),
    [
        (f'[{_SERVER}, "--project-root", "~nosuchuser-op/p"]', "~nosuchuser-op/p"),
        (f'[{_SERVER}, "--project-root=~nosuchuser-op/p"]', "~nosuchuser-op/p"),
        (f'[{_SERVER}, "--project-root", "\\u0000"]', None),
    ],
)
def test_an_explicit_wrong_or_unresolvable_root_still_overrides_the_environment(
    tmp_path: Path, monkeypatch, args: str, target: str | None, which: str
) -> None:
    monkeypatch.chdir(tmp_path)
    ws = _Workspace(tmp_path, monkeypatch)
    ws.write(
        which,
        '[mcp_servers.openphysics]\ncommand = "python"\n'
        f"args = {args}\n"
        f'env = {{ OPENPHYSICS_PROJECT_ROOT = "{ws.project}" }}\n',
    )

    row = ws.rows()["mcp_routing"]

    expected = f"The {which} openphysics MCP entry has no complete project-root target."
    if target is not None:
        expected = f"Codex MCP routing points at {ws.base / target}, not {ws.project}."
    assert row.status == "blocking"
    assert row.message == expected
    assert row.setup_action_id == _ACTION


@pytest.mark.parametrize("which", ["global", "project"])
def test_an_entry_with_no_explicit_root_takes_the_envs(
    tmp_path: Path, monkeypatch, which: str
) -> None:
    ws = _Workspace(tmp_path, monkeypatch)
    ws.write(
        which,
        f'[mcp_servers.openphysics]\ncommand = "python"\nargs = [{_SERVER}]\n'
        f'env = {{ OPENPHYSICS_PROJECT_ROOT = "{ws.project}" }}\n',
    )

    row = ws.rows()["mcp_routing"]

    if which == "project":
        assert row.status == "ready"
        assert row.message == f"Per-project Codex MCP routing points at {ws.project}."
    else:
        assert row.status == "warning"
        assert row.message.startswith(
            f"Codex MCP routing for {ws.project} is served by the global entry."
        )


# --- one file under two spellings is named once ----------------------------------------


def test_a_codex_home_linked_to_the_projects_codex_is_named_once(
    tmp_path: Path, monkeypatch
) -> None:
    project_codex = tmp_path.resolve() / "project" / ".codex"
    project_codex.mkdir(parents=True)
    link = tmp_path.resolve() / "home-link"
    link.symlink_to(project_codex)
    ws = _Workspace(tmp_path, monkeypatch, home=link)

    result = ws.adapter.run_setup_action("fix_mcp_routing", ws.project)

    assert result.changed_files == [ws.project_config]
    parsed = tomllib.loads(ws.project_config.read_text(encoding="utf-8"))
    assert parsed["mcp_servers"]["openphysics"]["args"][-1] == str(ws.project)
    assert pre_call_hook_registered(codex_home=ws.home)


# --- a project config the editor cannot read -------------------------------------------


@pytest.mark.skipif(
    os.name != "posix" or (hasattr(os, "geteuid") and os.geteuid() == 0),
    reason="POSIX permissions",
)
def test_a_codex_directory_that_cannot_be_searched_is_not_edited(
    tmp_path: Path, monkeypatch
) -> None:
    ws = _Workspace(tmp_path, monkeypatch)
    codex_dir = ws.project / ".codex"
    codex_dir.mkdir()
    codex_dir.chmod(0)
    try:
        with pytest.raises(OpenPhysicsError) as raised:
            ws.adapter.run_setup_action("fix_mcp_routing", ws.project)
    finally:
        codex_dir.chmod(0o755)

    # The editor's own read refuses it, as a file it cannot read.
    cannot = f"[Errno {errno.EACCES}] {os.strerror(errno.EACCES)}: '{ws.project_config}'"
    assert str(raised.value) == (
        f"{ws.project_config} could not be read ({cannot}). "
        f"Repair {ws.project_config} (or move it aside), then run 'Fix MCP Routing'."
    )
    assert not ws.project_config.exists()


def test_a_project_config_in_a_symlink_loop_is_not_edited(
    tmp_path: Path, monkeypatch, compositions
) -> None:
    ws = _Workspace(tmp_path, monkeypatch)
    ws.project_config.parent.mkdir()
    ws.project_config.symlink_to(ws.project_config)
    remedy = f"Repair {ws.project_config} (or move it aside), then run 'Fix MCP Routing'."
    cannot = f"[Errno {errno.ELOOP}] {os.strerror(errno.ELOOP)}: '{ws.project_config}'"
    sentence = f"{ws.project_config} could not be read ({cannot})"

    row = ws.rows()["mcp_routing"]
    target = _render(ws, compositions)["codex.project_mcp_routing"]
    with pytest.raises(OpenPhysicsError) as raised:
        ws.adapter.run_setup_action("fix_mcp_routing", ws.project)

    # The editor's own read refuses it, as a file it cannot read.
    assert row.message == f"Codex MCP routing could not be read: {sentence}."
    assert row.remedy == remedy
    assert target.compatibility_notes[0] == f"{sentence}. {remedy}"
    assert str(raised.value) == f"{sentence}. {remedy}"
    assert ws.project_config.is_symlink()


# --- a readback's capital, wherever it begins a sentence ---------------------------------


def test_a_readback_begins_the_compose_targets_note_with_a_capital(
    tmp_path: Path, monkeypatch, compositions
) -> None:
    ws = _Workspace(tmp_path, monkeypatch)
    _unread_hooks(monkeypatch)

    target = _render(ws, compositions)["codex.hooks_settings"]

    assert target.compatibility_notes[0] == (
        f"The edited text of {ws.global_config} does not read back as the configuration "
        "meant."
    )


def test_an_edit_past_the_size_cap_begins_the_compose_targets_note_with_a_capital(
    tmp_path: Path, monkeypatch, compositions
) -> None:
    ws = _Workspace(tmp_path, monkeypatch)
    monkeypatch.setattr(codex_toml, "SIZE_LIMIT", 64)

    target = _render(ws, compositions)["codex.hooks_settings"]

    assert target.compatibility_notes[0] == (
        f"The edit would take {ws.global_config} past 64 bytes, the largest file "
        f"OpenPhysics edits. Repair {ws.global_config}, then run 'Fix MCP Routing'."
    )


def test_a_readback_as_the_second_refusal_of_the_action_begins_with_a_capital(
    tmp_path: Path, monkeypatch
) -> None:
    ws = _Workspace(tmp_path, monkeypatch)
    ws.write("project", "[mcp_servers.openphysics\n")
    _unread_hooks(monkeypatch)

    with pytest.raises(OpenPhysicsError) as raised:
        ws.adapter.run_setup_action("fix_mcp_routing", ws.project)

    error = str(raised.value)
    assert error.startswith(f"{ws.project_config} is not valid TOML (")
    assert error.endswith(
        f"). Repair {ws.project_config} (or move it aside), then run 'Fix MCP Routing'. "
        f"The edited text of {ws.global_config} does not read back as the configuration "
        "meant."
    )


def _dotted_interpreter(monkeypatch) -> None:
    """The project entry's command is an interpreter whose path holds more
    than 1,024 dots on its line, a value of OpenPhysics's own."""
    dotted = "/opt/" + "a." * 1100 + "/python"
    monkeypatch.setattr(
        CodexAdapter,
        "_mcp_server_command",
        lambda self, root: (dotted, ["-m", "openphysics.mcp.server", "--project-root", str(root)]),
    )


_DOTS = (
    "The edit would put a line of more than 1024 dots into {path}, which OpenPhysics "
    "does not read."
)


def test_the_routing_row_over_an_edit_of_too_many_dots_has_no_action_and_no_remedy(
    tmp_path: Path, monkeypatch
) -> None:
    ws = _Workspace(tmp_path, monkeypatch)
    _dotted_interpreter(monkeypatch)

    row = ws.rows()["mcp_routing"]

    assert row.message == (
        f"No openphysics MCP server entry in {ws.project_config} or the global Codex "
        f"config. {_DOTS.format(path=ws.project_config)}"
    )
    assert row.remedy is None
    assert row.setup_action_id is None


def test_an_edit_of_too_many_dots_is_logged_under_its_own_event(
    tmp_path: Path, monkeypatch
) -> None:
    ws = _Workspace(tmp_path, monkeypatch)
    _dotted_interpreter(monkeypatch)
    recorder = _Recorder()
    monkeypatch.setattr(CodexAdapter, "_logger", lambda self: recorder)

    _run_action(ws)

    assert "codex_config_edit_too_long" in recorder.events
    assert "codex_config_readback" not in recorder.events


def test_the_compose_note_of_an_edit_of_too_many_dots_is_its_sentence_alone(
    tmp_path: Path, monkeypatch, compositions
) -> None:
    ws = _Workspace(tmp_path, monkeypatch)
    _dotted_interpreter(monkeypatch)

    target = _render(ws, compositions)["codex.project_mcp_routing"]

    assert target.write_policy == "manual"
    assert target.compatibility_notes[0] == _DOTS.format(path=ws.project_config)
    assert not ws.project_config.exists()
