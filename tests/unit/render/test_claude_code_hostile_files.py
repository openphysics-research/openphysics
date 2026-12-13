"""The Claude Code adapter over harness files that are no regular file, are
over the harness-file module's bound, do not decode, cannot be written, or sit
in a directory that cannot be searched.

A `CLAUDE.md` the import write cannot read or write is a `manual` target,
with its own note, in the compose and in 'Configure MCP',
which still writes its other files; a `CLAUDE.md` that is not UTF-8 reads as
"cannot be told" on its row. A `CLAUDE.md` the system refuses to read is not
an absent one: its prose is kept. A pipe or a link to `/dev/zero` at a config
file, a skill file or an agent file returns and answers as a file the adapter
cannot read or write does, and a config file that is not UTF-8 is refused as
one that is not valid JSON, as are a link loop at a config file and a config
file nested deeper than the parser goes; the `.mcp.json` row over such a file
carries the loader's remedy and no action. A link loop at `CLAUDE.md`, at
which nothing can be reached, is an absent file. The `manual` target fails no
harness, whatever stands at its destination.
"""

from __future__ import annotations

import copy
import errno
import json
import os
from pathlib import Path
from typing import Any

import pytest

from hostile_files import (
    HOSTILE,
    ROOT,
    link_into,
    locked,
    loop,
    needs_posix,
    needs_unsearchable,
    over_bound,
    returns_within,
    still_standing,
)
from openphysics.adapters import generate as gen
from openphysics.errors import OpenPhysicsError
from openphysics.project import DEFAULT_CONFIG
from openphysics.providers.claude_code import ClaudeCodeAdapter
from openphysics.providers.claude_code.hooks_settings import (
    FIX_THE_FILE,
    pre_call_hook_registered,
)
from openphysics.providers.claude_code.setup_actions import OPENPHYSICS_CLAUDE_MD_IMPORT

_HAND_EDIT = (
    f"Add the line `{OPENPHYSICS_CLAUDE_MD_IMPORT}` to the CLAUDE.md Claude Code "
    "reads for this workspace by hand."
)


@pytest.fixture(scope="module")
def composition() -> dict[str, Any]:
    config = copy.deepcopy(DEFAULT_CONFIG)
    return gen._compose_for_harnesses(
        staff=config["staff"],
        capabilities=config["capabilities"],
        harnesses=("claude_code",),
        compose_state=None,
    )


class _Project:
    def __init__(self, tmp_path: Path) -> None:
        self.root = tmp_path.resolve() / "project"
        (self.root / ".openphysics").mkdir(parents=True)
        self.adapter = ClaudeCodeAdapter()

    def render(self, composition: dict[str, Any]) -> gen.HarnessAdapterResult:
        result = returns_within(
            30,
            lambda: gen._render_compositions(
                self.root, harnesses=("claude_code",), compositions=composition
            ),
        )
        return result.per_harness["claude_code"]

    def rows(self) -> dict[str, Any]:
        checks = returns_within(10, lambda: self.adapter.readiness_checks(self.root))
        return {row.id: row for row in checks}

    def action(self) -> Any:
        def run() -> Any:
            try:
                return self.adapter.run_setup_action("create_mcp_config", self.root)
            except OpenPhysicsError as exc:
                return exc

        return returns_within(10, run)

    def attention_reads(self) -> tuple[Any, ...]:
        return returns_within(
            10,
            lambda: (
                pre_call_hook_registered(self.root),
                self.adapter.hook_firing_surface(self.root),
                self.adapter.attention_config_paths(self.root),
            ),
        )


def _targets(per: gen.HarnessAdapterResult) -> dict[str, Any]:
    return {target.target_id: target for target in per.targets}


def _not_written(path: Path, reason: str) -> str:
    return (
        f"{path} could not be written ({reason}), so the OpenPhysics import line "
        "is not installed."
    )


def _assert_manual(per: gen.HarnessAdapterResult, path: Path, reason: str) -> None:
    assert per.diagnostics == []
    target = _targets(per)["claude_code.root_guidance"]
    assert target.write_policy == "manual"
    assert target.compatibility_notes == [_not_written(path, reason), _HAND_EDIT]


def _assert_action(outcome: Any, project: _Project, path: Path, reason: str) -> None:
    assert not isinstance(outcome, BaseException), outcome
    clause = _not_written(path, reason).removesuffix(".")
    # The hooks' clause, which the import line's follows, says they were
    # registered, or, after a compose wrote them, that the file holds them.
    assert any(
        f"{hooks}; {clause}." in outcome.message
        for hooks in (
            "registered OpenPhysics hooks in .claude/settings.json",
            ".claude/settings.json already registers the OpenPhysics hooks",
        )
    ), outcome.message
    # The clause ends with the message's one full stop.
    assert f"{clause}.." not in outcome.message
    assert ".." not in outcome.message
    assert outcome.metadata["claude_md_import_added"] is False
    assert path not in outcome.changed_files
    # The other files are written.
    assert json.loads((project.root / ".mcp.json").read_text())["mcpServers"]["openphysics"]
    assert (project.root / ".claude" / "settings.local.json").is_file()
    assert (project.root / ".claude" / "settings.json").is_file()


@needs_posix
@pytest.mark.parametrize("kind", ["fifo", "over_bound"])
def test_a_claude_md_that_is_no_readable_file_is_the_manual_target(
    tmp_path: Path, composition: dict[str, Any], kind: str
) -> None:
    project = _Project(tmp_path)
    claude_md = HOSTILE[kind](project.root / "CLAUDE.md")
    reason = "not a regular file" if kind == "fifo" else "larger than 16 MiB"
    _assert_manual(project.render(composition), claude_md, reason)
    rows = project.rows()
    assert rows["root_guidance"].status == "warning"
    _assert_action(project.action(), project, claude_md, reason)
    project.attention_reads()
    assert still_standing(claude_md, kind)


def test_a_claude_md_that_is_a_directory_is_the_manual_target(
    tmp_path: Path, composition: dict[str, Any]
) -> None:
    project = _Project(tmp_path)
    claude_md = project.root / "CLAUDE.md"
    claude_md.mkdir()
    _assert_manual(project.render(composition), claude_md, "not a regular file")
    _assert_action(project.action(), project, claude_md, "not a regular file")


def test_a_claude_md_that_is_not_utf8(tmp_path: Path, composition: dict[str, Any]) -> None:
    project = _Project(tmp_path)
    claude_md = project.root / "CLAUDE.md"
    claude_md.write_bytes(b"caf\xe9\n")
    try:
        claude_md.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        reason = str(exc)
    _assert_manual(project.render(composition), claude_md, reason)
    row = project.rows()["root_guidance"]
    assert row.status == "unknown"
    assert row.message == (
        "CLAUDE.md cannot be read as UTF-8, so whether it holds the OpenPhysics "
        "import line cannot be told; the next compose leaves it untouched."
    )
    _assert_action(project.action(), project, claude_md, reason)
    assert claude_md.read_bytes() == b"caf\xe9\n"


@pytest.mark.skipif(os.name != "posix" or ROOT, reason="needs a file the user cannot write")
def test_a_claude_md_that_cannot_be_written(tmp_path: Path, composition: dict[str, Any]) -> None:
    project = _Project(tmp_path)
    claude_md = project.root / "CLAUDE.md"
    claude_md.write_text("# mine\n", encoding="utf-8")
    claude_md.chmod(0o444)
    try:
        _assert_manual(project.render(composition), claude_md, "Permission denied")
        _assert_action(project.action(), project, claude_md, "Permission denied")
    finally:
        claude_md.chmod(0o644)
    assert claude_md.read_text(encoding="utf-8") == "# mine\n"


def test_a_claude_md_over_the_bound_reports_no_failed_harness(
    tmp_path: Path, composition: dict[str, Any]
) -> None:
    project = _Project(tmp_path)
    over_bound(project.root / "CLAUDE.md")
    per = project.render(composition)
    assert per.diagnostics == []


def test_an_absent_claude_md_is_created(tmp_path: Path, composition: dict[str, Any]) -> None:
    project = _Project(tmp_path)
    per = project.render(composition)
    assert "claude_code.root_guidance" not in _targets(per)
    assert OPENPHYSICS_CLAUDE_MD_IMPORT in (project.root / "CLAUDE.md").read_text()


@needs_posix
@pytest.mark.parametrize("kind", ["fifo", "zero_link", "over_bound"])
@pytest.mark.parametrize(
    "name", [".mcp.json", ".claude/settings.json", ".claude/settings.local.json"]
)
def test_a_config_file_that_cannot_be_read(
    tmp_path: Path, composition: dict[str, Any], kind: str, name: str
) -> None:
    project = _Project(tmp_path)
    path = HOSTILE[kind](project.root / name)
    per = project.render(composition)
    rows = project.rows()
    outcome = project.action()
    registered, _surface, _paths = project.attention_reads()
    assert still_standing(path, kind)
    # 'Configure MCP' refuses a file its writers cannot read, as one they
    # cannot parse.
    assert isinstance(outcome, OpenPhysicsError)
    if name == ".claude/settings.json":
        # The render over a settings file it cannot read keeps raising.
        assert per.diagnostics
        assert registered is False
        assert rows["hooks_registration"].status == "blocking"
    if name == ".mcp.json":
        reason = "not a regular file" if kind != "over_bound" else "larger than 16 MiB"
        assert rows["mcp_config"].message == f".mcp.json could not be parsed: {reason}"
        # The action refuses the file too, so the row offers none, and the
        # loader's remedy.
        assert rows["mcp_config"].setup_action_id is None
        assert rows["mcp_config"].remedy == FIX_THE_FILE


@needs_posix
@pytest.mark.parametrize("kind", ["fifo", "fifo_link", "zero_link"])
@pytest.mark.parametrize("which", ["skill", "agent", "canon"])
def test_a_skill_agent_or_canon_file_that_is_no_regular_file_fails_the_render(
    tmp_path: Path, composition: dict[str, Any], kind: str, which: str
) -> None:
    project = _Project(tmp_path)
    assert project.render(composition).diagnostics == []
    path = {
        "skill": next(iter(sorted((project.root / ".claude" / "skills").glob("*/SKILL.md")))),
        "agent": next(iter(sorted((project.root / ".claude" / "agents").glob("openphysics-*.md")))),
        "canon": project.root / ".openphysics" / "generated" / "claude_code" / "CLAUDE.md",
    }[which]
    path.unlink()
    HOSTILE[kind](path)
    per = project.render(composition)
    assert per.diagnostics and "not a regular file" in per.diagnostics[0]
    project.rows()
    assert still_standing(path, kind)


@needs_unsearchable
def test_links_into_a_directory_that_cannot_be_searched(
    tmp_path: Path, composition: dict[str, Any]
) -> None:
    project = _Project(tmp_path)
    elsewhere = tmp_path / "elsewhere"
    claude_md = link_into(project.root / "CLAUDE.md", elsewhere / "a")
    link_into(project.root / ".mcp.json", elsewhere / "b")
    with locked(elsewhere):
        per = project.render(composition)
        rows = project.rows()
        outcome = project.action()
    # The root guidance link is written through, and the write is refused.
    assert _targets(per)["claude_code.root_guidance"].write_policy == "manual"
    assert _targets(per)["claude_code.root_guidance"].compatibility_notes[0] == (
        _not_written(claude_md, "Permission denied")
    )
    assert rows["root_guidance"].status == "warning"
    assert rows["mcp_config"].message == (
        f".mcp.json could not be parsed: [Errno 13] Permission denied: "
        f"'{project.root / '.mcp.json'}'"
    )
    assert isinstance(outcome, OpenPhysicsError)
    assert claude_md.is_symlink()


@needs_unsearchable
def test_a_settings_link_into_a_directory_that_cannot_be_searched(
    tmp_path: Path, composition: dict[str, Any]
) -> None:
    project = _Project(tmp_path)
    link_into(project.root / ".claude" / "settings.json", tmp_path / "elsewhere")
    with locked(tmp_path / "elsewhere"):
        per = project.render(composition)
        rows = project.rows()
        registered = project.attention_reads()[0]
    # The render over a settings file it cannot read keeps raising: the
    # harness is reported as failed.
    assert per.diagnostics
    assert rows["hooks_registration"].status == "blocking"
    assert registered is False


@needs_unsearchable
def test_a_claude_directory_that_cannot_be_searched_answers_every_row(
    tmp_path: Path,
) -> None:
    project = _Project(tmp_path)
    (project.root / ".claude" / "skills").mkdir(parents=True)
    with locked(project.root / ".claude"):
        rows = project.rows()
        project.attention_reads()
    assert {"mcp_config", "hooks_registration", "root_guidance"} <= set(rows)


@needs_posix
def test_the_idempotence_check_passes_over_a_claude_md_that_cannot_be_read(
    tmp_path: Path,
) -> None:
    project = _Project(tmp_path)
    HOSTILE["fifo"](project.root / "CLAUDE.md")
    config = copy.deepcopy(DEFAULT_CONFIG)
    staff = [m for m in config["staff"] if m.get("slot") == "main"]
    returns_within(
        60,
        lambda: gen.check_idempotent(
            project.root,
            staff=staff,
            capabilities=config["capabilities"],
            harnesses=("claude_code",),
        ),
    )


@needs_unsearchable
def test_the_compose_at_a_claude_directory_that_cannot_be_searched(
    tmp_path: Path, composition: dict[str, Any]
) -> None:
    project = _Project(tmp_path)
    (project.root / ".claude").mkdir()
    with locked(project.root / ".claude"):
        per = project.render(composition)
        outcome = project.action()
    # The writes raise the OSError of their own writes, and the regeneration
    # reports the harness as failed; the action refuses a settings file it
    # cannot read.
    assert per.diagnostics
    assert isinstance(outcome, BaseException)


@pytest.mark.skipif(os.name != "posix" or ROOT, reason="needs a file the user cannot read")
def test_a_claude_md_the_system_refuses_to_read_keeps_its_prose(
    tmp_path: Path, composition: dict[str, Any]
) -> None:
    project = _Project(tmp_path)
    claude_md = project.root / "CLAUDE.md"
    claude_md.write_bytes(b"# my own prose\n")
    claude_md.chmod(0o200)
    try:
        _assert_manual(project.render(composition), claude_md, "Permission denied")
        _assert_action(project.action(), project, claude_md, "Permission denied")
    finally:
        claude_md.chmod(0o644)
    assert claude_md.read_bytes() == b"# my own prose\n"


@pytest.mark.parametrize(
    "name", [".mcp.json", ".claude/settings.json", ".claude/settings.local.json"]
)
def test_a_config_file_that_is_not_utf8_is_refused_by_the_action_and_left(
    tmp_path: Path, name: str
) -> None:
    project = _Project(tmp_path)
    path = project.root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b'{"caf\xe9": 1}\n')
    outcome = project.action()
    assert isinstance(outcome, OpenPhysicsError)
    assert str(outcome) == (
        f"{name} isn't valid JSON, so OpenPhysics left it unchanged. "
        "Fix the file, then re-run Configure MCP."
    )
    assert path.read_bytes() == b'{"caf\xe9": 1}\n'


@pytest.mark.parametrize("held", ["[1, 2]\n", '"a string"\n', "42\n"], ids=["list", "string", "number"])
@pytest.mark.parametrize(
    "name", [".mcp.json", ".claude/settings.json", ".claude/settings.local.json"]
)
def test_a_config_file_that_holds_no_json_object_is_refused_and_the_three_left(
    tmp_path: Path, name: str, held: str
) -> None:
    """Valid JSON that is no object is refused before anything is written,
    by the action and by the compose's hook writer, and none of the three
    files is changed."""
    from openphysics.providers.claude_code.hooks_settings import merge_claude_hooks_settings

    project = _Project(tmp_path)
    names = (".mcp.json", ".claude/settings.json", ".claude/settings.local.json")
    for each in names:
        (project.root / each).parent.mkdir(parents=True, exist_ok=True)
        (project.root / each).write_text("{}\n" if each != name else held, encoding="utf-8")
    before = {each: (project.root / each).read_bytes() for each in names}
    outcome = project.action()
    assert isinstance(outcome, OpenPhysicsError)
    assert str(outcome) == (
        f"{name} doesn't hold a JSON object, so OpenPhysics left it unchanged. "
        "Fix the file, then re-run Configure MCP."
    )
    if name == ".claude/settings.json":
        with pytest.raises(OpenPhysicsError, match="doesn't hold a JSON object"):
            merge_claude_hooks_settings(project.root)
    assert {each: (project.root / each).read_bytes() for each in names} == before


@pytest.mark.parametrize("held", ["[1, 2]\n", '"a string"\n', "42\n"], ids=["list", "string", "number"])
def test_the_mcp_row_over_a_file_that_holds_no_json_object_gives_the_loaders_sentence(
    tmp_path: Path, held: str
) -> None:
    """The row reads the file as the action's loader refuses it: the loader's
    sentence, and no action, which would refuse the file too."""
    project = _Project(tmp_path)
    (project.root / ".mcp.json").write_text(held, encoding="utf-8")
    rows = project.rows()
    assert "provider_runtime" not in rows
    row = rows["mcp_config"]
    assert row.status == "blocking"
    assert row.message == (
        ".mcp.json doesn't hold a JSON object, so OpenPhysics left it unchanged. "
        "Fix the file, then re-run Configure MCP."
    )
    assert row.setup_action_id is None
    assert row.remedy is None
    assert {"hooks_registration", "root_guidance"} <= set(rows)


@pytest.mark.parametrize(
    "held",
    [b'{"mcpServers": {},\n', b"not json\n", b'{"caf\xe9": 1}\n'],
    ids=["trailing_comma", "not_json", "not_utf8"],
)
def test_the_mcp_row_over_a_file_that_is_not_json_offers_no_action(
    tmp_path: Path, held: bytes
) -> None:
    """The configure action's loader refuses a file that is not JSON, so the
    row names the parse failure and offers no action that would refuse it."""
    project = _Project(tmp_path)
    (project.root / ".mcp.json").write_bytes(held)
    row = project.rows()["mcp_config"]
    assert row.status == "blocking"
    assert row.message.startswith(".mcp.json could not be parsed: ")
    assert row.setup_action_id is None
    assert row.remedy == FIX_THE_FILE
    assert isinstance(project.action(), OpenPhysicsError)
    assert (project.root / ".mcp.json").read_bytes() == held


@needs_posix
@pytest.mark.parametrize("joined", [False, True])
def test_the_mcp_row_for_an_unknown_users_project_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, joined: bool,
) -> None:
    import pwd

    def unknown_user(user: str):
        raise KeyError(user)

    monkeypatch.setattr(pwd, "getpwnam", unknown_user)
    monkeypatch.chdir(tmp_path)
    project = _Project(tmp_path)
    written = "~openphysics-no-such-user/project"
    args = [f"--project-root={written}"] if joined else ["--project-root", written]
    path = project.root / ".mcp.json"
    path.write_text(json.dumps({"mcpServers": {"openphysics": {"args": args}}}))

    row = project.rows()["mcp_config"]

    assert row.status == "blocking"
    assert row.message == (
        f".mcp.json openphysics entry points at {tmp_path / written}, not {project.root}."
    )
    assert row.setup_action_id == "claude_code.create_mcp_config"


@pytest.mark.parametrize("joined", [False, True])
def test_readiness_and_mcp_startup_expand_the_same_project_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, joined: bool,
) -> None:
    from openphysics.providers.codex import CodexAdapter
    from openphysics.service import resolve_project_root

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    project = _Project(tmp_path)
    written = "~/project"
    args = [f"--project-root={written}"] if joined else ["--project-root", written]
    entry = {"command": "python", "args": args}
    (project.root / ".mcp.json").write_text(json.dumps({"mcpServers": {"openphysics": entry}}))
    codex = CodexAdapter(codex_home=tmp_path / "codex")

    assert project.rows()["mcp_config"].status == "ready"
    assert codex._routing_target_from_entry(entry) == (project.root, "args")
    assert resolve_project_root(written) == project.root
    monkeypatch.setenv("OPENPHYSICS_PROJECT_ROOT", written)
    assert resolve_project_root() == project.root


_DEEP = b"[" * 100_000 + b"]" * 100_000


@pytest.mark.parametrize(
    "name", [".mcp.json", ".claude/settings.json", ".claude/settings.local.json"]
)
def test_a_config_file_nested_past_the_parsers_depth_is_refused_in_words(
    tmp_path: Path, name: str
) -> None:
    project = _Project(tmp_path)
    path = project.root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(_DEEP)
    rows = project.rows()
    outcome = project.action()
    assert isinstance(outcome, OpenPhysicsError)
    assert str(outcome) == f"{name} isn't valid JSON, so OpenPhysics left it unchanged. {FIX_THE_FILE}"
    if name == ".mcp.json":
        row = rows["mcp_config"]
        assert row.status == "blocking"
        assert row.message.startswith(".mcp.json could not be parsed: ")
        assert row.setup_action_id is None
        assert row.remedy == FIX_THE_FILE
    assert path.read_bytes() == _DEEP


@pytest.mark.parametrize(
    "held",
    [
        {"mcpServers": [1]},
        {"mcpServers": "x"},
        {"mcpServers": {"openphysics": "x"}},
        {"mcpServers": {"openphysics": [1]}},
    ],
    ids=["servers_list", "servers_string", "entry_string", "entry_list"],
)
def test_the_mcp_row_over_servers_or_an_entry_of_the_wrong_shape_offers_the_action(
    tmp_path: Path, held: dict[str, Any]
) -> None:
    """The configure's writer puts its entry in the place of an ``mcpServers``
    or an entry that is no object, so the row reads them as a missing entry,
    with the action, and the action writes the entry."""
    project = _Project(tmp_path)
    (project.root / ".mcp.json").write_text(json.dumps(held), encoding="utf-8")
    rows = project.rows()
    assert "provider_runtime" not in rows
    row = rows["mcp_config"]
    assert row.status == "blocking"
    assert row.message == (
        ".mcp.json has no 'mcpServers.openphysics' entry. Run 'Configure MCP' to add it."
    )
    assert row.setup_action_id == "claude_code.create_mcp_config"
    assert not isinstance(project.action(), OpenPhysicsError)
    assert project.rows()["mcp_config"].status == "ready"


def _manual_claude_md(project: _Project, kind: str) -> Path:
    claude_md = project.root / "CLAUDE.md"
    if kind == "unreadable":
        claude_md.write_text("# mine\n", encoding="utf-8")
        claude_md.chmod(0)
    elif kind == "loop":
        loop(claude_md)
    elif kind == "directory":
        claude_md.mkdir()
    else:
        HOSTILE["fifo"](claude_md)
    return claude_md


@needs_unsearchable
@pytest.mark.parametrize("kind", ["unreadable", "loop", "directory", "fifo"])
def test_the_manual_target_over_a_claude_md_it_cannot_write_fails_no_harness(
    tmp_path: Path, composition: dict[str, Any], kind: str
) -> None:
    project = _Project(tmp_path)
    claude_md = _manual_claude_md(project, kind)
    config = copy.deepcopy(DEFAULT_CONFIG)
    staff = [m for m in config["staff"] if m.get("slot") == "main"]
    try:
        per = project.render(composition)
        returns_within(
            60,
            lambda: gen.check_idempotent(
                project.root,
                staff=staff,
                capabilities=config["capabilities"],
                harnesses=("claude_code",),
            ),
        )
    finally:
        if kind == "unreadable":
            claude_md.chmod(0o644)
    assert per.diagnostics == []
    assert _targets(per)["claude_code.root_guidance"].write_policy == "manual"
    assert str(claude_md) not in per.written_files


# --- a link loop ---------------------------------------------------------------

_LOOP_REASON = os.strerror(errno.ELOOP)


@needs_posix
def test_a_mcp_json_that_is_a_loop_is_refused_in_words(tmp_path: Path) -> None:
    project = _Project(tmp_path)
    mcp_json = loop(project.root / ".mcp.json")
    row = project.rows()["mcp_config"]
    assert row.status == "blocking"
    assert row.message.startswith(".mcp.json could not be parsed: ")
    assert _LOOP_REASON in row.message
    assert row.setup_action_id is None
    assert row.remedy == FIX_THE_FILE
    outcome = project.action()
    assert isinstance(outcome, OpenPhysicsError)
    assert str(outcome) == f".mcp.json isn't valid JSON, so OpenPhysics left it unchanged. {FIX_THE_FILE}"
    assert mcp_json.is_symlink()


@needs_posix
def test_a_settings_file_that_is_a_loop_is_refused_by_the_loader(
    tmp_path: Path, composition: dict[str, Any]
) -> None:
    from openphysics.providers.claude_code.hooks_settings import load_json_object_or_refuse

    project = _Project(tmp_path)
    settings = loop(project.root / ".claude" / "settings.json")
    with pytest.raises(OpenPhysicsError, match="isn't valid JSON"):
        load_json_object_or_refuse(settings, ".claude/settings.json")
    per = project.render(composition)
    assert len(per.diagnostics) == 1
    assert "isn't valid JSON" in per.diagnostics[0]
    assert pre_call_hook_registered(project.root) is False
    assert isinstance(project.action(), OpenPhysicsError)
    assert settings.is_symlink()


@needs_posix
def test_a_claude_md_that_is_a_loop_is_nothing_there_and_cannot_be_written(
    tmp_path: Path, composition: dict[str, Any]
) -> None:
    project = _Project(tmp_path)
    claude_md = loop(project.root / "CLAUDE.md")
    per = project.render(composition)
    rows = project.rows()
    outcome = project.action()
    project.attention_reads()
    assert per.diagnostics == []
    target = _targets(per)["claude_code.root_guidance"]
    assert target.write_policy == "manual"
    # The read finds nothing there, and the write through the loop fails.
    assert target.compatibility_notes[0] == _not_written(claude_md, os.strerror(errno.ELOOP))
    assert target.compatibility_notes[1] == _HAND_EDIT
    assert rows["root_guidance"].status == "warning"
    assert not isinstance(outcome, BaseException), outcome
    assert _not_written(claude_md, os.strerror(errno.ELOOP)).removesuffix(".") in outcome.message
    assert claude_md.is_symlink()
