"""The Codex config writers and readers over files the old line-based writers
cut, and over files the editor or its guarded read refuses.

Five edits of a Codex ``config.toml`` go through the Codex TOML editor: the
project entry (the render and 'Fix MCP Routing'), the global entry's removal
(the action), the project-root markers and the hook registration (both
global), and the retire pass's removal of a project entry. Each test drives a
caller and asserts the file afterwards. Every read of the two files goes
through the editor's guarded read, so a file ``tomllib`` would choke on — an
integer past the conversion limit, a nesting past the recursion limit, a key
of thousands of dotted parts — is a file that does not parse to every reader,
and no caller raises anything but a refusal.
"""

from __future__ import annotations

import copy
import json
import os
import sys
import tomllib
from pathlib import Path
from typing import Any

import pytest

from openphysics.adapters import regenerate
from openphysics.errors import OpenPhysicsError
from openphysics.project import DEFAULT_CONFIG, ProjectPaths
from openphysics.providers import _retire, codex_toml
from openphysics.providers.codex import (
    _OPENPHYSICS_MCP_ENTRY_KEYS,
    CodexAdapter,
    _openphysics_mcp_entry_values,
)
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

_AS_ROOT = hasattr(os, "geteuid") and os.geteuid() == 0
_POSIX_PERMISSIONS = pytest.mark.skipif(
    os.name != "posix" or _AS_ROOT, reason="POSIX permissions"
)

#: Files ``tomllib`` cannot be handed whole: an integer past the conversion
#: limit (``ValueError``), a nesting past the recursion limit
#: (``RecursionError``), and a key of 2,000 dotted parts, which the cost guard
#: refuses before ``tomllib`` sees it.
_PATHOLOGICAL = {
    "integer": "a = " + "9" * 5000 + "\n",
    "nesting": "a = " + "[" * 1000 + "]" * 1000 + "\n",
    "long key": "x." * 1999 + "x = 1\n",
}


def _workspace(tmp_path: Path) -> tuple[Path, Path, CodexAdapter]:
    base = tmp_path.resolve()
    home = base / "codex-home"
    home.mkdir()
    project = base / "project"
    (project / ".openphysics").mkdir(parents=True)
    return project, home, CodexAdapter(codex_home=home)


def _render(project: Path, home: Path, monkeypatch) -> Any:
    """A Codex render of the default staff through the regeneration path."""
    monkeypatch.setenv("CODEX_HOME", str(home))
    config = copy.deepcopy(DEFAULT_CONFIG)
    result = regenerate(
        project,
        staff=[m for m in config["staff"] if m.get("slot") == "main"],
        capabilities=config["capabilities"],
        harnesses=("codex",),
    )
    assert result.ok, result.per_harness["codex"].diagnostics
    return {target.target_id: target for target in result.per_harness["codex"].targets}


def _entry(project: Path) -> dict[str, Any]:
    return {
        "command": sys.executable,
        "args": ["-P", "-m", "openphysics.mcp.server", "--project-root", str(project)],
        "default_tools_approval_mode": "approve",
    }


# --- the project entry ---------------------------------------------------------------

_PROJECT_ENTRY_FORMS = {
    "inline table": (
        '[profiles.mine]\nmodel = "o"\n\n[mcp_servers]\n'
        'openphysics = { command = "python", args = ["-m", "openphysics.mcp.server"] }\n'
    ),
    "dotted keys": (
        'mcp_servers.openphysics.command = "python"\n'
        'mcp_servers.openphysics.args = ["-m", "openphysics.mcp.server"]\n'
    ),
    "quoted key": (
        '[mcp_servers."openphysics"]\ncommand = "python"\n'
        'args = ["-m", "openphysics.mcp.server"]\n'
    ),
    "header-like line in a string": (
        'note = """\n[mcp_servers.openphysics]\nmine\n"""\n\n'
        '[mcp_servers.openphysics]\ncommand = "python"\n'
    ),
}


@pytest.mark.parametrize("form", sorted(_PROJECT_ENTRY_FORMS))
def test_the_project_entry_replaces_an_entry_of_any_form(
    tmp_path: Path, form: str
) -> None:
    project, _home, adapter = _workspace(tmp_path)
    path = project_codex_config_path(project)
    path.parent.mkdir()
    path.write_text(_PROJECT_ENTRY_FORMS[form], encoding="utf-8")

    adapter._write_project_mcp_entry(project)

    text = path.read_text(encoding="utf-8")
    parsed = tomllib.loads(text)
    assert parsed["mcp_servers"]["openphysics"] == _entry(project)
    if form == "inline table":
        assert text.startswith('[profiles.mine]\nmodel = "o"\n\n')
    if form == "header-like line in a string":
        assert parsed["note"] == "[mcp_servers.openphysics]\nmine\n"


def test_the_project_entry_keeps_comments_blank_lines_and_crlf(tmp_path: Path) -> None:
    project, _home, adapter = _workspace(tmp_path)
    path = project_codex_config_path(project)
    path.parent.mkdir()
    original = (
        '[profiles.mine]\r\nmodel = "o"\r\n\r\n[mcp_servers.openphysics]\r\n'
        'command = "old"\r\n# my note about the next table\r\n\r\n'
        '[mcp_servers.user]\r\ncommand = "node"\r\n\r\n\r\n'
    )
    path.write_bytes(original.encode("utf-8"))

    adapter._write_project_mcp_entry(project)

    data = path.read_bytes().decode("utf-8")
    assert "\n" not in data.replace("\r\n", "")
    assert data.startswith('[profiles.mine]\r\nmodel = "o"\r\n\r\n[mcp_servers.openphysics]\r\n')
    assert data.endswith(
        '\r\n# my note about the next table\r\n\r\n[mcp_servers.user]\r\ncommand = "node"\r\n\r\n\r\n'
    )
    assert tomllib.loads(data)["mcp_servers"]["openphysics"] == _entry(project)


# --- a person's keys in the project entry ----------------------------------------------

_TIMEOUTS = "startup_timeout_sec = 30\ntool_timeout_sec = 120\n"
_HEADER = "[mcp_servers.openphysics]\n"


def _set_consent(project: Path, value: bool) -> None:
    """The project's own ``integration.auto_whitelist_tools``."""
    ProjectPaths(project).config_path.write_text(
        json.dumps({"integration": {"auto_whitelist_tools": value}}), encoding="utf-8"
    )


def _entry_lines(project: Path, *, command: str | None = None, consent: bool = True) -> str:
    """The lines of the entry's keys as the file holds them: ``command``
    (this interpreter where none is given), ``args`` for ``project`` and,
    with the consent, the approval mode."""
    lines = (
        f"command = {json.dumps(command or sys.executable)}\n"
        f'args = ["-P", "-m", "openphysics.mcp.server", "--project-root", {json.dumps(str(project))}]\n'
    )
    return lines + ('default_tools_approval_mode = "approve"\n' if consent else "")


def _keys_to_set(project: Path, *, consent: bool = True) -> str:
    return "Set these keys of the mcp_servers.openphysics entry:\n" + _entry_lines(
        project, consent=consent
    ).rstrip("\n")


def test_the_owned_keys_are_every_key_the_entry_is_written_with() -> None:
    written: set[str] = set()
    for consent in (True, False):
        values = _openphysics_mcp_entry_values(
            command="/py", args=["-m", "openphysics.mcp.server"], auto_whitelist=consent
        )
        assert set(values) <= set(_OPENPHYSICS_MCP_ENTRY_KEYS), consent
        written |= set(values)
    assert written == set(_OPENPHYSICS_MCP_ENTRY_KEYS)


def test_a_compose_keeps_a_persons_keys_in_the_project_entry(
    tmp_path: Path, monkeypatch
) -> None:
    project, home, _adapter = _workspace(tmp_path)
    path = project_codex_config_path(project)
    path.parent.mkdir()
    path.write_text(_HEADER + _entry_lines(project, command="/another/python") + _TIMEOUTS, encoding="utf-8")

    _render(project, home, monkeypatch)

    composed = _HEADER + _entry_lines(project) + _TIMEOUTS
    assert path.read_text(encoding="utf-8") == composed
    # With the consent withdrawn the key OpenPhysics wrote goes, and the
    # person's keys stand; given again, the file is the first compose's.
    _set_consent(project, False)
    _render(project, home, monkeypatch)
    assert path.read_text(encoding="utf-8") == _HEADER + _entry_lines(project, consent=False) + _TIMEOUTS
    _set_consent(project, True)
    _render(project, home, monkeypatch)
    assert path.read_text(encoding="utf-8") == composed


def test_fix_mcp_routing_twice_over_an_entry_with_a_persons_key(tmp_path: Path) -> None:
    project, home, adapter = _workspace(tmp_path)
    path = project_codex_config_path(project)
    path.parent.mkdir()
    path.write_text(
        _HEADER + _entry_lines(project, command="/another/python") + "# mine\n" + _TIMEOUTS,
        encoding="utf-8",
    )
    composed = _HEADER + _entry_lines(project) + "# mine\n" + _TIMEOUTS

    first = adapter.run_setup_action("fix_mcp_routing", project)

    assert path.read_text(encoding="utf-8") == composed
    assert path in first.changed_files
    second = adapter.run_setup_action("fix_mcp_routing", project)
    assert second.changed_files == []
    assert path.read_text(encoding="utf-8") == composed


def _dotted_entry_of_another_project(project: Path) -> str:
    other = project.parent / "other"
    args = json.dumps(["-m", "openphysics.mcp.server", "--project-root", str(other)])
    return (
        f"mcp_servers.openphysics.command = {json.dumps(sys.executable)}\n"
        f"mcp_servers.openphysics.args = {args}\n"
        "mcp_servers.openphysics.startup_timeout_sec = 30\n"
    )


def test_a_persons_key_by_dotted_keys_degrades_the_target_and_fails_the_action(
    tmp_path: Path, monkeypatch
) -> None:
    project, home, adapter = _workspace(tmp_path)
    path = project_codex_config_path(project)
    path.parent.mkdir()
    text = _dotted_entry_of_another_project(project)
    path.write_text(text, encoding="utf-8")
    expected = (
        f"{path} holds mcp_servers.openphysics in a form OpenPhysics does not edit. "
        f"OpenPhysics could not update its own entries in {path}.\n"
        f"{_keys_to_set(project)}\nThen start a new Codex session."
    )

    target = _render(project, home, monkeypatch)["codex.project_mcp_routing"]

    assert target.write_policy == "manual"
    assert target.compatibility_notes[0] == expected
    with pytest.raises(OpenPhysicsError) as raised:
        adapter.run_setup_action("fix_mcp_routing", project)
    assert str(raised.value).startswith(expected)
    assert path.read_text(encoding="utf-8") == text


def test_the_retire_pass_takes_the_project_entry_whole(tmp_path: Path) -> None:
    project, _home, _adapter = _workspace(tmp_path)
    path = project_codex_config_path(project)
    path.parent.mkdir()
    path.write_text(
        '[profiles.mine]\nmodel = "o"\n\n'
        + _HEADER
        + _entry_lines(project)
        + _TIMEOUTS
        + '\n[mcp_servers.openphysics.env]\nA = "1"\n',
        encoding="utf-8",
    )

    _retire.retire_previous_harness(project, incoming=_retire.CLAUDE_CODE)

    assert path.read_text(encoding="utf-8") == '[profiles.mine]\nmodel = "o"\n\n'


def test_the_action_takes_a_global_entry_whole(tmp_path: Path) -> None:
    project, home, adapter = _workspace(tmp_path)
    (home / "config.toml").write_text(
        _HEADER + _entry_lines(project) + "startup_timeout_sec = 90\n", encoding="utf-8"
    )

    adapter.run_setup_action("fix_mcp_routing", project)

    assert "mcp_servers" not in tomllib.loads((home / "config.toml").read_text(encoding="utf-8"))
    assert project_codex_config_path(project).read_text(encoding="utf-8") == _HEADER + _entry_lines(project)


# --- the global entry's removal, the markers and the hooks, through the action -------


def test_the_action_leaves_a_users_string_that_holds_a_header_line(tmp_path: Path) -> None:
    project, home, adapter = _workspace(tmp_path)
    original = 'note = """\n[mcp_servers.openphysics]\nmine\n"""\nmodel = "o"\n'
    (home / "config.toml").write_text(original, encoding="utf-8")

    adapter.run_setup_action("fix_mcp_routing", project)

    text = (home / "config.toml").read_text(encoding="utf-8")
    parsed = tomllib.loads(text)
    assert parsed["note"] == "[mcp_servers.openphysics]\nmine\n"
    assert parsed["model"] == "o"
    assert pre_call_hook_registered(codex_home=home)
    assert advisory_hooks_registered(codex_home=home)


@pytest.mark.parametrize(
    "global_entry",
    [
        '[mcp_servers]\nopenphysics = { command = "python", args = ["-m", "openphysics.mcp.server"] }\n',
        'mcp_servers.openphysics.command = "python"\n'
        'mcp_servers.openphysics.args = ["-m", "openphysics.mcp.server"]\n',
        '[mcp_servers."openphysics"]\ncommand = "python -m openphysics.mcp.server"\n',
    ],
)
def test_the_action_removes_a_global_entry_of_any_form(
    tmp_path: Path, global_entry: str
) -> None:
    project, home, adapter = _workspace(tmp_path)
    (home / "config.toml").write_text(
        global_entry + '\n[profiles.mine]\nmodel = "o"\n', encoding="utf-8"
    )

    result = adapter.run_setup_action("fix_mcp_routing", project)

    parsed = tomllib.loads((home / "config.toml").read_text(encoding="utf-8"))
    assert "mcp_servers" not in parsed
    assert parsed["profiles"] == {"mine": {"model": "o"}}
    assert result.changed_files == [project_codex_config_path(project), home / "config.toml"]


def test_the_action_keeps_a_global_files_comment_blank_lines_and_crlf(
    tmp_path: Path,
) -> None:
    project, home, adapter = _workspace(tmp_path)
    original = (
        'project_root_markers = [".git", ".openphysics"]\r\n\r\n'
        '[mcp_servers.openphysics]\r\ncommand = "old -m openphysics.mcp.server"\r\n'
        '# my note about the next table\r\n\r\n'
        '[profiles.mine]\r\nmodel = "o"\r\n\r\n\r\n'
    )
    (home / "config.toml").write_bytes(original.encode("utf-8"))

    adapter.run_setup_action("fix_mcp_routing", project)

    data = (home / "config.toml").read_bytes().decode("utf-8")
    assert "\n" not in data.replace("\r\n", "")
    assert data.startswith(
        'project_root_markers = [".git", ".openphysics"]\r\n\r\n'
        '# my note about the next table\r\n\r\n[profiles.mine]\r\nmodel = "o"\r\n\r\n\r\n'
    )
    assert "mcp_servers" not in tomllib.loads(data)


@pytest.mark.parametrize(
    ("original", "kept"),
    [
        # A nested array above the declaration.
        ('matrix = [\n  [1, 2],\n]\nproject_root_markers = [".git"]\n', {"matrix": [[1, 2]]}),
        # A user's string that holds a declaration line.
        (
            'note = """\nproject_root_markers = ["x"]\n"""\n',
            {"note": 'project_root_markers = ["x"]\n'},
        ),
    ],
)
def test_the_markers_write_keeps_what_the_old_writer_cut(
    tmp_path: Path, original: str, kept: dict
) -> None:
    _project, home, _adapter = _workspace(tmp_path)
    (home / "config.toml").write_text(original, encoding="utf-8")

    ensure_project_root_markers(codex_home=home)

    parsed = tomllib.loads((home / "config.toml").read_text(encoding="utf-8"))
    assert parsed["project_root_markers"][-2:] == [".git", ".openphysics"]
    for key, value in kept.items():
        assert parsed[key] == value


def test_the_markers_write_keeps_crlf(tmp_path: Path) -> None:
    _project, home, _adapter = _workspace(tmp_path)
    (home / "config.toml").write_bytes(b'[profiles.mine]\r\nmodel = "o"\r\n')

    ensure_project_root_markers(codex_home=home)

    assert (home / "config.toml").read_bytes() == (
        b'project_root_markers = [".git", ".openphysics"]\r\n[profiles.mine]\r\nmodel = "o"\r\n'
    )


def test_a_users_empty_marker_is_left_out_of_the_markers_written(tmp_path: Path) -> None:
    _project, home, _adapter = _workspace(tmp_path)
    (home / "config.toml").write_text('project_root_markers = ["", ".hg"]\n', encoding="utf-8")

    ensure_project_root_markers(codex_home=home)

    assert (home / "config.toml").read_text(encoding="utf-8") == (
        'project_root_markers = [".hg", ".git", ".openphysics"]\n'
    )


def test_the_hooks_write_keeps_crlf_and_a_string_that_holds_a_block_of_ours(
    tmp_path: Path,
) -> None:
    _project, home, _adapter = _workspace(tmp_path)
    original = (
        'note = """\r\n[[hooks.PreToolUse]]\r\nmatcher = "x"\r\n\r\n[[hooks.PreToolUse.hooks]]\r\n'
        'type = "command"\r\ncommand = "/py -m openphysics.hooks.pre_call --harness codex"\r\n'
        '"""\r\n'
    )
    (home / "config.toml").write_bytes(original.encode("utf-8"))

    write_codex_hooks_settings(codex_home=home)

    data = (home / "config.toml").read_bytes().decode("utf-8")
    assert data.startswith(original)
    assert "\n" not in data.replace("\r\n", "")
    assert pre_call_hook_registered(codex_home=home)
    assert advisory_hooks_registered(codex_home=home)


def test_the_retire_pass_keeps_a_comment_blank_lines_and_crlf(tmp_path: Path) -> None:
    project, _home, _adapter = _workspace(tmp_path)
    path = project_codex_config_path(project)
    path.parent.mkdir()
    path.write_bytes(
        b'[profiles.mine]\r\nmodel = "o"\r\n\r\n[mcp_servers.openphysics]\r\n'
        b'command = "python"\r\nargs = ["-m", "openphysics.mcp.server"]\r\n'
        b"# my note about the next table\r\n\r\n"
        b'[mcp_servers.user]\r\ncommand = "node"\r\n\r\n\r\n'
    )

    result = _retire.retire_previous_harness(project, incoming=_retire.CLAUDE_CODE)

    assert result.metadata["artifacts"] == [".codex/config.toml ([mcp_servers.openphysics])"]
    assert path.read_bytes() == (
        b'[profiles.mine]\r\nmodel = "o"\r\n\r\n# my note about the next table\r\n\r\n'
        b'[mcp_servers.user]\r\ncommand = "node"\r\n\r\n\r\n'
    )


# --- the agent files' strings ---------------------------------------------------------


def test_the_agent_files_share_the_entrys_field_lines(tmp_path: Path) -> None:
    from openphysics.providers.codex import _openphysics_mcp_entry_fields

    project, _home, adapter = _workspace(tmp_path)
    path, _ = adapter._write_project_mcp_entry(project)
    command, args, auto = adapter._openphysics_mcp_entry(project)
    assert path.read_text(encoding="utf-8").splitlines()[1:] == _openphysics_mcp_entry_fields(
        command=command, args=args, auto_whitelist=auto
    )


# --- files tomllib cannot be handed whole ---------------------------------------------


@pytest.mark.parametrize("kind", sorted(_PATHOLOGICAL))
def test_every_reader_of_the_global_file_reads_a_pathological_one_as_unparseable(
    tmp_path: Path, kind: str
) -> None:
    _project, home, _adapter = _workspace(tmp_path)
    text = _PATHOLOGICAL[kind]
    (home / "config.toml").write_text(text, encoding="utf-8")

    assert pre_call_hook_registered(codex_home=home) is False
    assert advisory_hooks_registered(codex_home=home) is False
    assert hooks_trust_state(codex_home=home) == "unknown"
    assert hooks_trust_breakdown(codex_home=home)["registered"] is False
    with pytest.raises(codex_toml.CodexTomlRefused):
        load_project_root_markers(codex_home=home)
    ensure_project_root_markers(codex_home=home)
    assert (home / "config.toml").read_text(encoding="utf-8") == text


@pytest.mark.parametrize("which", ["global", "project"])
@pytest.mark.parametrize("kind", sorted(_PATHOLOGICAL))
def test_every_caller_completes_over_a_pathological_config(
    tmp_path: Path, monkeypatch, kind: str, which: str
) -> None:
    project, home, adapter = _workspace(tmp_path)
    text = _PATHOLOGICAL[kind]
    path = home / "config.toml" if which == "global" else project_codex_config_path(project)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")

    rows = {row.id: row for row in adapter.readiness_checks(project)}
    assert rows["mcp_routing"].message.startswith(
        f"Codex MCP routing could not be read: {path} "
    )

    targets = _render(project, home, monkeypatch)
    degraded = "codex.hooks_settings" if which == "global" else "codex.project_mcp_routing"
    assert targets[degraded].write_policy == "manual"
    assert targets[degraded].compatibility_notes[0].startswith(f"{path} ")

    with pytest.raises(OpenPhysicsError) as raised:
        adapter.run_setup_action("fix_mcp_routing", project)
    assert type(raised.value) is OpenPhysicsError
    assert str(raised.value).startswith(f"{path} ")

    result = _retire.retire_previous_harness(project, incoming=_retire.CLAUDE_CODE)
    assert result.metadata["failed"] == []
    assert path.read_text(encoding="utf-8") == text


# --- the render path -------------------------------------------------------------------


class _Recorder:
    def __init__(self) -> None:
        self.warnings: list[tuple[str, str, str]] = []

    def warning(self, component: str, event: str, message: str, **_kwargs: Any) -> bool:
        self.warnings.append((component, event, message))
        return True

    def __getattr__(self, name: str):
        return lambda *args, **kwargs: True


@_POSIX_PERMISSIONS
def test_a_refused_project_entry_degrades_its_target_and_the_render_completes(
    tmp_path: Path, monkeypatch
) -> None:
    project, home, _adapter = _workspace(tmp_path)
    path = project_codex_config_path(project)
    path.parent.mkdir()
    path.write_text("# mine\n", encoding="utf-8")
    path.chmod(0o444)
    try:
        targets = _render(project, home, monkeypatch)
    finally:
        path.chmod(0o644)

    target = targets["codex.project_mcp_routing"]
    assert target.write_policy == "manual"
    assert target.visibility_status == "unsupported"
    assert target.setup_required is True
    assert target.content_hash is None
    assert target.compatibility_notes[0].startswith(
        f"{path} is not writable. OpenPhysics could not update its own entries in "
        f"{path}.\nReplace the mcp_servers.openphysics entry with:\n"
    )
    assert target.compatibility_notes[0].endswith("\nThen start a new Codex session.")
    assert path.read_text(encoding="utf-8") == "# mine\n"
    assert targets["codex.hooks_settings"].write_policy == "merge"
    assert (project / "AGENTS.md").is_file()


@pytest.mark.parametrize(
    "text", ["hooks = 5\n", '[hooks]\nPreToolUse = [{matcher = "^Bash$", hooks = []}]\n']
)
def test_a_refused_hooks_registration_degrades_its_target_and_the_render_completes(
    tmp_path: Path, monkeypatch, text: str
) -> None:
    project, home, _adapter = _workspace(tmp_path)
    (home / "config.toml").write_text(text, encoding="utf-8")

    targets = _render(project, home, monkeypatch)

    target = targets["codex.hooks_settings"]
    assert target.write_policy == "manual"
    assert target.visibility_status == "unsupported"
    assert target.compatibility_notes[0].startswith(f"{home / 'config.toml'} ")
    assert targets["codex.project_mcp_routing"].write_policy == "merge"
    assert (project / "AGENTS.md").is_file()
    # The markers are written; the user's hooks are left as they stand.
    assert (home / "config.toml").read_text(encoding="utf-8") == (
        'project_root_markers = [".git", ".openphysics"]\n' + text
    )


def test_a_hooks_value_the_readers_do_not_read_gives_the_repair_remedy_on_the_target(
    tmp_path: Path, monkeypatch
) -> None:
    project, home, _adapter = _workspace(tmp_path)
    (home / "config.toml").write_text("hooks = 5\n", encoding="utf-8")

    targets = _render(project, home, monkeypatch)

    assert targets["codex.hooks_settings"].compatibility_notes[0] == (
        f"{home / 'config.toml'} holds hooks in a form OpenPhysics does not edit. "
        f"Repair {home / 'config.toml'}, then run 'Fix MCP Routing'."
    )


def test_a_global_file_that_is_not_utf8_degrades_the_hooks_target(
    tmp_path: Path, monkeypatch
) -> None:
    project, home, _adapter = _workspace(tmp_path)
    (home / "config.toml").write_bytes(b"model = \"\xe9t\xe9\"\n")

    targets = _render(project, home, monkeypatch)

    assert targets["codex.hooks_settings"].compatibility_notes[0] == (
        f"{home / 'config.toml'} is not UTF-8 text. "
        f"Repair {home / 'config.toml'}, then run 'Fix MCP Routing'."
    )
    assert (home / "config.toml").read_bytes() == b"model = \"\xe9t\xe9\"\n"


@_POSIX_PERMISSIONS
def test_a_refused_markers_write_is_logged_and_the_render_completes(
    tmp_path: Path, monkeypatch
) -> None:
    project, home, _adapter = _workspace(tmp_path)
    # The hooks stand, so only the markers have to be written.
    write_codex_hooks_settings(codex_home=home)
    config = home / "config.toml"
    before = config.read_bytes()
    recorder = _Recorder()
    monkeypatch.setattr(CodexAdapter, "_logger", lambda self: recorder)
    config.chmod(0o444)
    try:
        targets = _render(project, home, monkeypatch)
    finally:
        config.chmod(0o644)

    assert config.read_bytes() == before
    assert targets["codex.hooks_settings"].write_policy == "merge"
    assert (
        "provider.codex",
        "project_root_markers_not_written",
        f"{config} is not writable",
    ) in recorder.warnings


def test_the_retire_pass_never_raises_over_a_project_config_of_each_refusal(
    tmp_path: Path,
) -> None:
    """Each kind of file the editor refuses to take the entry out of."""
    ours = b'[mcp_servers.openphysics]\ncommand = "python"\nargs = ["-m", "openphysics.mcp.server"]\n'
    files = {
        "not valid TOML": ours + b"[mcp_servers.user\n",
        "not UTF-8": ours + b'[profiles.mine]\nmodel = "\xe9"\n',
        "byte-order mark": b"\xef\xbb\xbf" + ours,
        "long key": ("x." * 1999 + "x = 1\n").encode("utf-8") + ours,
        "dots": ("note = '" + "." * 1100 + "'\n").encode("utf-8") + ours,
        "shared value": (
            b'mcp_servers = { openphysics = { command = "python", args = ["-m", '
            b'"openphysics.mcp.server"] }, user = { command = "node" } }\n'
        ),
        "too large": b"# " + b"x" * (codex_toml.SIZE_LIMIT + 1) + b"\n" + ours,
    }
    for name, data in files.items():
        root = tmp_path / name.replace(" ", "-")
        (root / ".openphysics").mkdir(parents=True)
        path = project_codex_config_path(root)
        path.parent.mkdir()
        path.write_bytes(data)

        result = _retire.retire_previous_harness(root, incoming=_retire.CLAUDE_CODE)

        assert path.read_bytes() == data, name
        assert result.metadata["artifacts"] == [], name
        if name == "shared value":
            assert result.metadata["failed"] == [
                ".codex/config.toml (the entry could not be rewritten)"
            ]
        else:
            assert result.metadata["failed"] == [], name
