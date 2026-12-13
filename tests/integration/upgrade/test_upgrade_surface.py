"""``openphysics upgrade`` covers the paths a regeneration can write or remove,
and nothing else (release-process.md § Authored Source Safety).

The snapshot, the restore and the ``--backup`` copy cover that surface. The
restore makes no link: a link the regeneration removed stays removed and is
named, and a path that changed during the upgrade is left and named. Anything
it could not put back fails the upgrade with one error that names each path,
after what the upgrade would otherwise have answered.
"""

from __future__ import annotations

import copy
import json
import os
import shutil
import stat
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

import openphysics.adapters as adapters_module
import openphysics.adapters.generate as generate_module
from openphysics.adapters import regenerate
from openphysics.daemon import create_app
from openphysics.errors import OpenPhysicsError
from openphysics.project import DEFAULT_CONFIG, ProjectPaths
from openphysics.providers import _harness_files
from openphysics.service import (
    BackendService,
    UpgradeRegenerationError,
    UpgradeRestoreError,
    _restore_adapter_outputs,
    _snapshot_adapter_outputs,
)
from openphysics.version import backend_version

pytestmark = pytest.mark.skipif(os.name != "posix", reason="links are POSIX here")

_ROOT = os.name == "posix" and os.geteuid() == 0

_AMBIENT = Path(".openphysics") / "generated" / "claude_code" / "CLAUDE.md"
_HAND_EDIT = "\n<!-- USER HAND EDIT -->\n"
_NOT_PUT_BACK = "The upgrade could not put these files back as they were:"
_CHANGED = "changed during the upgrade, so it was left"


def _init(project_root: Path, provider: str = "claude_code") -> TestClient:
    client = TestClient(create_app(project_root=project_root))
    response = client.post(
        "/project/initialize",
        json={"provider": provider, "assistant_orchestrator": "split"},
    )
    assert response.status_code == 200
    return client


def _edit(path: Path) -> str:
    edited = path.read_text(encoding="utf-8") + _HAND_EDIT
    path.write_text(edited, encoding="utf-8")
    return edited


def _drift_file(project_root: Path, provider: str) -> Path:
    """A file the regeneration overwrites, which a hand edit makes drift."""
    if provider == "claude_code":
        return project_root / _AMBIENT
    return _skill_dir(project_root, ".codex/skills") / "SKILL.md"


def _skill_dir(project_root: Path, location: str = ".claude/skills") -> Path:
    """A skill directory the regeneration keeps."""
    return sorted(
        entry
        for entry in (project_root / location).iterdir()
        if entry.name.startswith("openphysics-") and entry.is_dir()
    )[0]


def _after_the_regeneration(monkeypatch: pytest.MonkeyPatch, step) -> None:  # type: ignore[no-untyped-def]
    """Run ``step`` once the regeneration has written, before the upgrade
    compares and restores: another program, or the person, at work."""
    real = adapters_module.regenerate

    def regenerate_then(*args, **kwargs):  # type: ignore[no-untyped-def]
        result = real(*args, **kwargs)
        step()
        return result

    monkeypatch.setattr(adapters_module, "regenerate", regenerate_then)


def _blocked_lead(*drift: str) -> list[str]:
    return [
        "The upgrade was blocked: the regeneration would overwrite "
        f"{len(drift)} file(s) that differ from the current backend (v{backend_version()}):",
        *(f"  ~ {rel}" for rel in drift),
    ]


def _removed(link: str, target: Path | str) -> str:
    return f"{link}: a link to {target}, which the upgrade removed; OpenPhysics makes no links"


def _copied(project_root: Path, line: str) -> Path:
    """The directory the line after a failed restore's paths names, where the
    earlier bytes of the files it could not put back were written."""
    prefix = "A copy of these files as they were before the upgrade is in "
    assert line.startswith(prefix) and line.endswith("."), line
    copy = project_root / line[len(prefix) : -1]
    assert copy.parent == project_root / ".openphysics" / "upgrade-backup"
    return copy


# --- what the regeneration does not write is left as it is -------------------


def test_a_blocked_upgrade_leaves_what_another_program_wrote_meanwhile(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = _init(project_root)
    ambient = project_root / _AMBIENT
    edited = _edit(ambient)
    settings = project_root / ".claude" / "settings.json"
    settings_before = settings.read_bytes()
    local = project_root / ".claude" / "settings.local.json"
    foreign = project_root / ".claude" / "foreign.json"
    guidance = project_root / ".openphysics" / "generated" / "project_guidance.md"
    graphs = project_root / ".openphysics" / "generated" / "cluster_graphs" / "new.json"

    def another_program() -> None:
        foreign.write_text('{"theirs": 1}\n', encoding="utf-8")
        local.write_text('{"theirs": 2}\n', encoding="utf-8")
        guidance.write_text("# written by the engine\n", encoding="utf-8")
        graphs.parent.mkdir(parents=True, exist_ok=True)
        graphs.write_text("{}\n", encoding="utf-8")

    _after_the_regeneration(monkeypatch, another_program)
    response = client.post("/project/upgrade", json={})

    assert response.status_code == 200
    assert response.json()["blocked"] is True
    assert foreign.read_text(encoding="utf-8") == '{"theirs": 1}\n'
    assert local.read_text(encoding="utf-8") == '{"theirs": 2}\n'
    assert guidance.read_text(encoding="utf-8") == "# written by the engine\n"
    assert graphs.read_text(encoding="utf-8") == "{}\n"
    assert ambient.read_text(encoding="utf-8") == edited
    assert settings.read_bytes() == settings_before


def test_a_persons_files_two_levels_down_in_a_skill_directory_are_left(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = _init(project_root)
    edited = _edit(project_root / _AMBIENT)
    refs = _skill_dir(project_root) / "refs"
    refs.mkdir()
    (refs / "notes.md").write_text("mine\n", encoding="utf-8")
    _after_the_regeneration(
        monkeypatch, lambda: (refs / "new.md").write_text("made meanwhile\n", encoding="utf-8")
    )

    response = client.post("/project/upgrade", json={})

    assert response.status_code == 200
    assert response.json()["blocked"] is True
    assert (refs / "notes.md").read_text(encoding="utf-8") == "mine\n"
    assert (refs / "new.md").read_text(encoding="utf-8") == "made meanwhile\n"
    assert (project_root / _AMBIENT).read_text(encoding="utf-8") == edited


def test_the_backup_copies_the_surfaces_files_and_no_other(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = _init(project_root)
    _edit(project_root / _AMBIENT)
    (project_root / ".claude" / "mine.json").write_text("{}\n", encoding="utf-8")
    mine = project_root / ".claude" / "skills" / "mine"
    mine.mkdir()
    (mine / "SKILL.md").write_text("mine\n", encoding="utf-8")
    staged: set[str] = set()
    real = adapters_module.regenerate

    def look_first(*args, **kwargs):  # type: ignore[no-untyped-def]
        backup = project_root / ".openphysics" / "upgrade-backup"
        stamp = next(backup.iterdir())
        staged.update(
            path.relative_to(stamp).as_posix() for path in stamp.rglob("*") if path.is_file()
        )
        return real(*args, **kwargs)

    monkeypatch.setattr(adapters_module, "regenerate", look_first)
    response = client.post("/project/upgrade", json={"backup": True})

    assert response.status_code == 200
    assert {_AMBIENT.as_posix(), ".claude/settings.json", "CLAUDE.md", ".mcp.json"} <= staged
    assert not staged & {
        ".claude/mine.json",
        ".claude/skills/mine/SKILL.md",
        ".claude/settings.local.json",
    }


# --- links ----------------------------------------------------------------------


@pytest.mark.parametrize("second_edit", [False, True])
def test_a_hand_edit_behind_a_linked_generated_root_is_blocked_and_restored(
    project_root: Path, tmp_path: Path, second_edit: bool
) -> None:
    client = _init(project_root)
    ambient = project_root / _AMBIENT
    elsewhere = tmp_path / "linked-generated"
    ambient.parent.rename(elsewhere)
    ambient.parent.symlink_to(elsewhere, target_is_directory=True)
    edited = _edit(ambient)
    expected_drift = [_AMBIENT.as_posix()]
    if second_edit:
        skill = _skill_dir(project_root) / "SKILL.md"
        _edit(skill)
        expected_drift.append(skill.relative_to(project_root).as_posix())

    response = client.post("/project/upgrade", json={})

    assert response.status_code == 200
    assert response.json()["drift"] == sorted(expected_drift)
    assert response.json()["blocked"] is True
    assert os.readlink(ambient.parent) == str(elsewhere)
    assert (elsewhere / ambient.name).read_text(encoding="utf-8") == edited


@pytest.mark.parametrize("edit_target", [pytest.param(False, id="guard-unchanged"), True])
def test_a_removed_generated_root_link_keeps_changed_earlier_bytes(
    project_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, edit_target: bool
) -> None:
    client = _init(project_root)
    link = (project_root / _AMBIENT).parent
    target = tmp_path / "generated"
    link.rename(target)
    link.symlink_to(target, target_is_directory=True)
    ambient = target / _AMBIENT.name
    before = _edit(ambient) if edit_target else ambient.read_text(encoding="utf-8")
    _edit(_skill_dir(project_root) / "SKILL.md")
    _after_the_regeneration(monkeypatch, link.unlink)

    response = client.post("/project/upgrade", json={})

    assert response.status_code == 400
    assert not os.path.lexists(link)
    lines = response.json()["detail"].splitlines()
    if edit_target:
        assert f"{_AMBIENT.as_posix()}: {_CHANGED}" in lines
        copy = _copied(project_root, lines[-1])
        assert (copy / _AMBIENT).read_text(encoding="utf-8") == before
    else:
        assert ambient.read_text(encoding="utf-8") == before
        assert not (project_root / ".openphysics" / "upgrade-backup").exists()


def test_the_dangling_agents_md_link_ends_as_it_began(
    project_root: Path,
) -> None:
    client = _init(project_root, "codex")
    _edit(_drift_file(project_root, "codex"))
    agents = project_root / "AGENTS.md"
    agents.unlink()
    (project_root / "docs").mkdir()
    agents.symlink_to(Path("docs") / "agents.md")

    response = client.post("/project/upgrade", json={})

    assert response.status_code == 200
    assert response.json()["blocked"] is True
    assert agents.is_symlink() and os.readlink(agents) == "docs/agents.md"
    assert not (project_root / "docs" / "agents.md").exists()


def test_a_link_a_sweep_removed_stays_removed_and_the_upgrade_names_it(
    project_root: Path, tmp_path: Path
) -> None:
    client = _init(project_root)
    ambient = project_root / _AMBIENT
    edited = _edit(ambient)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "SKILL.md").write_text("the person's\n", encoding="utf-8")
    stale = project_root / ".claude" / "skills" / "openphysics-stale"
    stale.symlink_to(elsewhere)

    response = client.post("/project/upgrade", json={})

    assert response.status_code == 400
    assert response.json()["detail"].split("\n") == [
        *_blocked_lead(_AMBIENT.as_posix()),
        _NOT_PUT_BACK,
        _removed(".claude/skills/openphysics-stale", elsewhere),
    ]
    assert not os.path.lexists(stale)
    assert (elsewhere / "SKILL.md").read_text(encoding="utf-8") == "the person's\n"
    assert ambient.read_text(encoding="utf-8") == edited


def test_a_recorded_link_a_person_repointed_meanwhile_is_left_and_named(
    project_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = _init(project_root)
    edited = _edit(project_root / _AMBIENT)
    skill = _skill_dir(project_root)
    first = tmp_path / "first" / skill.name
    first.parent.mkdir()
    shutil.move(skill, first)
    skill.symlink_to(first)
    second = tmp_path / "second"
    second.mkdir()
    (second / "SKILL.md").write_text("the person's own\n", encoding="utf-8")
    (second / "extra.md").write_text("theirs\n", encoding="utf-8")

    def repoint() -> None:
        skill.unlink()
        skill.symlink_to(second)

    _after_the_regeneration(monkeypatch, repoint)
    response = client.post("/project/upgrade", json={})

    assert response.status_code == 400
    lines = response.json()["detail"].split("\n")
    assert lines[-3:-1] == [_NOT_PUT_BACK, f".claude/skills/{skill.name}: {_CHANGED}"]
    _copied(project_root, lines[-1])
    assert os.readlink(skill) == str(second)
    assert (second / "SKILL.md").read_text(encoding="utf-8") == "the person's own\n"
    assert (second / "extra.md").read_text(encoding="utf-8") == "theirs\n"
    assert (project_root / _AMBIENT).read_text(encoding="utf-8") == edited


def test_a_dangling_link_repointed_at_a_persons_file_leaves_that_file(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = _init(project_root, "codex")
    _edit(_drift_file(project_root, "codex"))
    agents = project_root / "AGENTS.md"
    agents.unlink()
    (project_root / "docs").mkdir()
    agents.symlink_to(Path("docs") / "agents.md")
    notes = project_root / "notes.md"
    notes.write_text("the person's notes\n", encoding="utf-8")

    def repoint() -> None:
        agents.unlink()
        agents.symlink_to("notes.md")

    _after_the_regeneration(monkeypatch, repoint)
    response = client.post("/project/upgrade", json={})

    assert response.status_code == 400
    lines = response.json()["detail"].split("\n")
    assert lines[-2:] == [_NOT_PUT_BACK, f"AGENTS.md: {_CHANGED}"]
    assert os.readlink(agents) == "notes.md"
    assert notes.read_text(encoding="utf-8") == "the person's notes\n"


def test_a_file_a_person_swapped_for_a_link_meanwhile_is_left_and_named(
    project_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = _init(project_root)
    ambient = project_root / _AMBIENT
    _edit(ambient)
    theirs = tmp_path / "theirs.md"
    theirs.write_text("the person's file\n", encoding="utf-8")

    def swap() -> None:
        ambient.unlink()
        ambient.symlink_to(theirs)

    _after_the_regeneration(monkeypatch, swap)
    response = client.post("/project/upgrade", json={})

    assert response.status_code == 400
    lines = response.json()["detail"].split("\n")
    assert lines[-3:-1] == [_NOT_PUT_BACK, f"{_AMBIENT.as_posix()}: {_CHANGED}"]
    _copied(project_root, lines[-1])
    assert ambient.is_symlink()
    assert theirs.read_text(encoding="utf-8") == "the person's file\n"


def test_guard_a_file_under_two_names_is_removed_once(project_root: Path) -> None:
    """A guard: the restore before the narrowed surface removed it once too."""
    client = _init(project_root)
    edited = _edit(project_root / _AMBIENT)
    (project_root / ".codex").mkdir(exist_ok=True)
    (project_root / ".codex" / "skills").symlink_to(Path("..") / ".claude" / "skills")
    skill = _skill_dir(project_root)
    shutil.rmtree(skill)

    response = client.post("/project/upgrade", json={})

    assert response.status_code == 200
    assert response.json()["blocked"] is True
    assert not (skill / "SKILL.md").exists()
    assert (project_root / _AMBIENT).read_text(encoding="utf-8") == edited


def test_a_hand_edit_through_a_linked_skill_location_counts_as_drift(
    project_root: Path,
) -> None:
    client = _init(project_root, "codex")
    codex_skills = project_root / ".codex" / "skills"
    claude_skills = project_root / ".claude" / "skills"
    claude_skills.mkdir(parents=True, exist_ok=True)
    for entry in codex_skills.iterdir():
        shutil.move(entry, claude_skills / entry.name)
    codex_skills.rmdir()
    codex_skills.symlink_to(Path("..") / ".claude" / "skills")
    skill = _skill_dir(project_root, ".codex/skills") / "SKILL.md"
    edited = _edit(skill)

    response = client.post("/project/upgrade", json={})

    assert response.status_code == 200
    body = response.json()
    assert body["blocked"] is True
    assert skill.relative_to(project_root).as_posix() in body["drift"]
    assert skill.read_text(encoding="utf-8") == edited


def test_a_skill_directory_linked_to_the_project_root_or_its_state_brings_nothing_in(
    project_root: Path,
) -> None:
    _init(project_root)
    skills = project_root / ".claude" / "skills"
    (skills / "openphysics-root").symlink_to(project_root)
    (skills / "openphysics-state").symlink_to(project_root / ".openphysics")

    snapshot = _snapshot_adapter_outputs(ProjectPaths(project_root), harnesses=("claude_code",))

    recorded = {*snapshot, *snapshot.links, *snapshot.others, *snapshot.left_out}
    linked = {skills / "openphysics-root", skills / "openphysics-state"}
    assert linked <= set(snapshot.links)
    assert not any(set(path.parents) & linked for path in recorded)
    assert project_root / ".openphysics" / "graph.db" not in recorded


# --- a restore that cannot put everything back ----------------------------------


@pytest.mark.skipif(_ROOT, reason="needs a file the user cannot write")
def test_a_rewrite_that_fails_does_not_stop_the_others_and_is_named(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _init(project_root)
    ambient = project_root / _AMBIENT
    ambient_edited = _edit(ambient)
    skill = _skill_dir(project_root) / "SKILL.md"
    skill_edited = _edit(skill)
    _after_the_regeneration(monkeypatch, lambda: ambient.chmod(0o444))
    try:
        with pytest.raises(UpgradeRestoreError) as raised:
            BackendService(project_root).upgrade_project()
    finally:
        ambient.chmod(0o644)
    drift = sorted([_AMBIENT.as_posix(), skill.relative_to(project_root).as_posix()])
    lines = str(raised.value).split("\n")
    assert lines[:-1] == [
        *_blocked_lead(*drift),
        _NOT_PUT_BACK,
        f"{_AMBIENT.as_posix()}: {os.strerror(13)}",
    ]
    copy = _copied(project_root, lines[-1])
    assert (copy / _AMBIENT).read_text(encoding="utf-8") == ambient_edited
    assert {path.relative_to(copy) for path in copy.rglob("*") if path.is_file()} == {_AMBIENT}
    assert skill.read_text(encoding="utf-8") == skill_edited


def test_a_composition_that_fails_under_backup_keeps_and_names_the_staged_copy(
    project_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _init(project_root)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    stale = project_root / ".claude" / "skills" / "openphysics-stale"
    stale.symlink_to(elsewhere)
    real = adapters_module.regenerate

    def regenerate_and_fail(*args, **kwargs):  # type: ignore[no-untyped-def]
        real(*args, **kwargs)
        failed = SimpleNamespace(
            ok=False,
            diagnostics=[SimpleNamespace(severity="error", message="the source is broken")],
        )
        return SimpleNamespace(composition=failed, per_harness={}, ok=False)

    monkeypatch.setattr(adapters_module, "regenerate", regenerate_and_fail)
    with pytest.raises(UpgradeRestoreError) as raised:
        BackendService(project_root).upgrade_project(backup=True)

    lines = str(raised.value).split("\n")
    assert lines[:4] == [
        "The composition failed:",
        "  - the source is broken",
        _NOT_PUT_BACK,
        _removed(".claude/skills/openphysics-stale", elsewhere),
    ]
    prefix, suffix = "The copy made before the upgrade is in ", "."
    assert len(lines) == 5 and lines[4].startswith(prefix) and lines[4].endswith(suffix)
    kept = project_root / lines[4][len(prefix) : -len(suffix)]
    assert kept.parent == project_root / ".openphysics" / "upgrade-backup"
    assert (kept / ".claude" / "settings.json").is_file()


# --- a regeneration that raises -------------------------------------------------


_ERROR_LEAD = "The regeneration ended in an error:"
_STAGE_KEPT = "The copy made before the upgrade is in "


def _render_then_raise(monkeypatch: pytest.MonkeyPatch, error: Exception, step=None) -> None:  # type: ignore[no-untyped-def]
    """Claude Code's renderer writes its files and then raises ``error``, an
    exception of a class the render pass does not catch."""
    real = generate_module._RENDERERS["claude_code"]

    def render_then_raise(*args, **kwargs):  # type: ignore[no-untyped-def]
        real(*args, **kwargs)
        if step is not None:
            step()
        raise error

    monkeypatch.setitem(generate_module._RENDERERS, "claude_code", render_then_raise)


_PUT_BACK_AFTER_ERROR = "The files it had written or removed were put back as they were."


def _log_records(project_root: Path, event: str) -> list[dict]:
    log = ProjectPaths(project_root).log_path
    records = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines() if line]
    return [record for record in records if record.get("event") == event]


@pytest.mark.parametrize("backup", [False, True], ids=["plain", "backup"])
def test_a_regeneration_that_raises_is_put_back_and_answered_in_words(
    project_root: Path, monkeypatch: pytest.MonkeyPatch, backup: bool
) -> None:
    _init(project_root)
    ambient = project_root / _AMBIENT
    edited = _edit(ambient)
    skill = _skill_dir(project_root) / "SKILL.md"
    skill_edited = _edit(skill)
    defect = KeyError("a defect in the adapter, after it wrote")
    _render_then_raise(monkeypatch, defect)

    with pytest.raises(UpgradeRegenerationError) as raised:
        BackendService(project_root).upgrade_project(backup=backup)

    assert raised.value.__cause__ is defect
    assert str(raised.value).split("\n") == [
        _ERROR_LEAD,
        "  - KeyError: 'a defect in the adapter, after it wrote'",
        _PUT_BACK_AFTER_ERROR,
    ]
    assert ambient.read_text(encoding="utf-8") == edited
    assert skill.read_text(encoding="utf-8") == skill_edited
    staged = project_root / ".openphysics" / "upgrade-backup"
    assert not staged.exists() or not any(staged.iterdir())
    (record,) = _log_records(project_root, "upgrade_regeneration_error")
    assert record["level"] == "error"
    assert record["context"]["harnesses"] == ["claude_code"]
    traceback_text = record["context"]["traceback"]
    assert traceback_text.startswith("Traceback (most recent call last):")
    assert "render_then_raise" in traceback_text
    assert traceback_text.rstrip().endswith("KeyError: 'a defect in the adapter, after it wrote'")


def test_the_route_answers_a_regeneration_that_raised_and_was_put_back_with_400(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = _init(project_root)
    edited = _edit(project_root / _AMBIENT)
    _render_then_raise(monkeypatch, RuntimeError("a defect"))

    response = client.post("/project/upgrade", json={})

    assert response.status_code == 400
    assert response.json()["detail"] == "\n".join(
        [_ERROR_LEAD, "  - RuntimeError: a defect", _PUT_BACK_AFTER_ERROR]
    )
    assert (project_root / _AMBIENT).read_text(encoding="utf-8") == edited


@pytest.mark.skipif(_ROOT, reason="needs a file the user cannot write")
@pytest.mark.parametrize("backup", [False, True], ids=["plain", "backup"])
def test_a_regeneration_that_raises_and_cannot_be_put_back_names_the_error_and_a_copy(
    project_root: Path, monkeypatch: pytest.MonkeyPatch, backup: bool
) -> None:
    _init(project_root)
    ambient = project_root / _AMBIENT
    edited = _edit(ambient)
    defect = KeyError("a defect")
    _render_then_raise(monkeypatch, defect, lambda: ambient.chmod(0o444))
    try:
        with pytest.raises(UpgradeRestoreError) as raised:
            BackendService(project_root).upgrade_project(backup=backup)
    finally:
        ambient.chmod(0o644)

    assert raised.value.__context__ is defect
    lines = str(raised.value).split("\n")
    assert lines[:-1] == [
        _ERROR_LEAD,
        "  - KeyError: 'a defect'",
        _NOT_PUT_BACK,
        f"{_AMBIENT.as_posix()}: {os.strerror(13)}",
    ]
    if backup:
        assert lines[-1].startswith(_STAGE_KEPT) and lines[-1].endswith(".")
        kept = project_root / lines[-1][len(_STAGE_KEPT) : -1]
    else:
        kept = _copied(project_root, lines[-1])
    assert (kept / _AMBIENT).read_text(encoding="utf-8") == edited
    (record,) = _log_records(project_root, "upgrade_regeneration_error")
    assert record["context"]["traceback"].rstrip().endswith("KeyError: 'a defect'")


@pytest.mark.parametrize("outcome", ["blocked", "render_failed", "exception"])
def test_a_codex_upgrade_reports_the_shared_config_write_on_failure(
    project_root: Path, monkeypatch: pytest.MonkeyPatch, outcome: str
) -> None:
    client = _init(project_root, "codex")
    shared = Path(os.environ["CODEX_HOME"]) / "config.toml"
    shared.write_text('model = "mine"\n', encoding="utf-8")
    skill = _drift_file(project_root, "codex")
    edited = _edit(skill)
    real = generate_module._RENDERERS["codex"]

    def render_then_fail(*args, **kwargs):
        real(*args, **kwargs)
        if outcome == "render_failed":
            raise OpenPhysicsError("render failed after the global write")
        raise RuntimeError("unexpected failure after the global write")

    if outcome in {"render_failed", "exception"}:
        monkeypatch.setitem(generate_module._RENDERERS, "codex", render_then_fail)

    response = client.post("/project/upgrade", json={})
    body = response.json()

    assert skill.read_text(encoding="utf-8") == edited
    after = shared.read_text(encoding="utf-8")
    assert all(text in after for text in ('model = "mine"', "project_root_markers", "[[hooks."))
    notice = f"The upgrade changed the shared Codex configuration at {shared}. Those changes remain."
    if outcome == "exception":
        assert response.status_code == 400
        assert notice in body["detail"]
    else:
        assert response.status_code == 200 and body["ok"] is False
        assert body["warnings"] == [notice]
        assert body.get("error") == ("render_failed" if outcome == "render_failed" else None)


def test_guard_a_blocked_codex_upgrade_does_not_report_a_noop_config_write(
    project_root: Path,
) -> None:
    client = _init(project_root, "codex")
    shared = Path(os.environ["CODEX_HOME"]) / "config.toml"
    original = shared.read_bytes()
    _edit(_drift_file(project_root, "codex"))

    response = client.post("/project/upgrade", json={})

    assert response.status_code == 200 and response.json()["blocked"]
    assert not response.json().get("warnings")
    assert shared.read_bytes() == original


# --- the harnesses the upgrade regenerates ----------------------------------------


def test_an_upgrade_leaves_the_files_of_the_harnesses_it_does_not_regenerate(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = _init(project_root)
    edited = _edit(project_root / _AMBIENT)
    codex = project_root / ".codex" / "config.toml"
    opencode = project_root / ".opencode" / "opencode.json"
    codex.parent.mkdir(exist_ok=True)
    opencode.parent.mkdir(exist_ok=True)
    codex.write_text('model = "mine"\n', encoding="utf-8")
    opencode.write_text('{"theme": "mine"}\n', encoding="utf-8")
    stale = project_root / ".codex" / "skills" / "openphysics-stale" / "SKILL.md"
    stale.parent.mkdir(parents=True)
    stale.write_text("a Codex skill of an earlier compose\n", encoding="utf-8")

    def the_person() -> None:
        codex.write_text('model = "mine, edited during the upgrade"\n', encoding="utf-8")
        opencode.write_text('{"theme": "mine, edited during the upgrade"}\n', encoding="utf-8")
        stale.unlink()

    _after_the_regeneration(monkeypatch, the_person)
    response = client.post("/project/upgrade", json={})

    assert response.status_code == 200
    assert response.json()["blocked"] is True
    assert codex.read_text(encoding="utf-8") == 'model = "mine, edited during the upgrade"\n'
    assert opencode.read_text(encoding="utf-8") == '{"theme": "mine, edited during the upgrade"}\n'
    assert not stale.exists()
    assert (project_root / _AMBIENT).read_text(encoding="utf-8") == edited


@pytest.mark.parametrize(
    ("provider", "other"), [("claude_code", "AGENTS.md"), ("codex", "CLAUDE.md")]
)
def test_a_blocked_upgrade_leaves_the_root_guidance_file_its_harness_does_not_write(
    project_root: Path, monkeypatch: pytest.MonkeyPatch, provider: str, other: str
) -> None:
    client = _init(project_root, provider)
    edited = _edit(_drift_file(project_root, provider))
    guidance = project_root / other
    guidance.write_text("# rules as they were when the upgrade began\n", encoding="utf-8")
    _after_the_regeneration(
        monkeypatch,
        lambda: guidance.write_text("# rules written during the upgrade\n", encoding="utf-8"),
    )

    response = client.post("/project/upgrade", json={})

    assert response.status_code == 200
    assert response.json()["blocked"] is True
    assert guidance.read_text(encoding="utf-8") == "# rules written during the upgrade\n"
    assert _drift_file(project_root, provider).read_text(encoding="utf-8") == edited


@pytest.mark.skipif(_ROOT, reason="needs a directory the user cannot list")
def test_a_directory_of_another_harness_that_cannot_be_listed_does_not_fail_the_upgrade(
    project_root: Path,
) -> None:
    client = _init(project_root)
    _edit(project_root / _AMBIENT)
    mine = project_root / ".codex" / "skills" / "openphysics-mine"
    mine.mkdir(parents=True)
    (mine / "SKILL.md").write_text("mine\n", encoding="utf-8")
    mine.chmod(0o000)
    try:
        response = client.post("/project/upgrade", json={})
    finally:
        mine.chmod(0o755)

    assert response.status_code == 200
    assert response.json()["blocked"] is True


# --- the restore, called directly -------------------------------------------------


def _composed(project_root: Path) -> ProjectPaths:
    """A project composed for Claude Code by the regeneration itself."""
    (project_root / ".git").mkdir(exist_ok=True)
    config = copy.deepcopy(DEFAULT_CONFIG)
    result = regenerate(
        project_root,
        staff=config["staff"],
        capabilities=config["capabilities"],
        harnesses=("claude_code",),
    )
    assert result.ok, result.per_harness
    return ProjectPaths(project_root)


def _snapshot(paths: ProjectPaths):  # type: ignore[no-untyped-def]
    return _snapshot_adapter_outputs(paths, harnesses=("claude_code",))


def _restore_error(paths: ProjectPaths, snapshot) -> list[str]:  # type: ignore[no-untyped-def]
    with pytest.raises(UpgradeRestoreError) as raised:
        _restore_adapter_outputs(paths, snapshot)
    return str(raised.value).split("\n")


def test_a_restore_leaves_every_file_that_holds_its_bytes(project_root: Path) -> None:
    paths = _composed(project_root)
    snapshot = _snapshot(paths)
    ambient = project_root / _AMBIENT
    before = {path: (os.stat(path).st_ino, os.stat(path).st_mtime_ns) for path in snapshot}
    assert len(before) > 10
    ambient.write_bytes(ambient.read_bytes() + b"\nregenerated over\n")

    _restore_adapter_outputs(paths, snapshot)

    assert ambient.read_bytes() == snapshot[ambient]
    for path, seen in before.items():
        if path != ambient:
            assert (os.stat(path).st_ino, os.stat(path).st_mtime_ns) == seen, path


def test_a_file_the_regeneration_removed_is_written_again_with_its_mode(
    project_root: Path,
) -> None:
    paths = _composed(project_root)
    skills = sorted(
        entry for entry in (project_root / ".claude" / "skills").iterdir() if entry.is_dir()
    )
    kept, gone = skills[0], skills[1]
    script = kept / "run.sh"
    script.write_text("#!/bin/sh\n", encoding="utf-8")
    script.chmod(0o755)
    private = kept / "notes.md"
    private.write_text("private\n", encoding="utf-8")
    private.chmod(0o600)
    gone_bytes = (gone / "SKILL.md").read_bytes()
    snapshot = _snapshot(paths)
    script.unlink()
    private.unlink()
    shutil.rmtree(gone)

    _restore_adapter_outputs(paths, snapshot)

    assert script.read_text(encoding="utf-8") == "#!/bin/sh\n"
    assert stat.S_IMODE(os.stat(script).st_mode) == 0o755
    assert private.read_text(encoding="utf-8") == "private\n"
    assert stat.S_IMODE(os.stat(private).st_mode) == 0o600
    assert (gone / "SKILL.md").read_bytes() == gone_bytes


def test_a_directory_the_regeneration_made_is_removed_with_its_files(project_root: Path) -> None:
    paths = _composed(project_root)
    snapshot = _snapshot(paths)
    made = project_root / ".claude" / "skills" / "openphysics-brand-new"
    made.mkdir()
    (made / "SKILL.md").write_text("a skill of the new release\n", encoding="utf-8")
    deeper = project_root / _AMBIENT.parent / "new" / "deeper"
    deeper.mkdir(parents=True)
    (deeper / "x.md").write_text("x\n", encoding="utf-8")
    kept = _skill_dir(project_root)
    (kept / "extra.md").write_text("made by the regeneration\n", encoding="utf-8")

    _restore_adapter_outputs(paths, snapshot)

    assert not made.exists()
    assert not (project_root / _AMBIENT.parent / "new").exists()
    assert not (kept / "extra.md").exists()
    assert kept.is_dir()


@pytest.mark.skipif(_ROOT, reason="needs a directory the user cannot list")
def test_what_the_snapshot_could_not_list_or_stat_is_named_only_where_it_changed(
    project_root: Path,
) -> None:
    paths = _composed(project_root)
    skills = sorted(
        entry for entry in (project_root / ".claude" / "skills").iterdir() if entry.is_dir()
    )
    unlisted, unsearchable = skills[0], skills[1]
    unlisted.chmod(0o300)
    unsearchable.chmod(0o600)
    try:
        snapshot = _snapshot(paths)
        assert unlisted in snapshot.unlisted
        assert unsearchable / "SKILL.md" in snapshot.left_out

        _restore_adapter_outputs(paths, snapshot)

        (unlisted / "new.md").write_text("written where nothing can be listed\n", encoding="utf-8")
        unsearchable.chmod(0o700)
        lines = _restore_error(paths, snapshot)
    finally:
        unlisted.chmod(0o755)
        unsearchable.chmod(0o755)
    assert lines == [
        _NOT_PUT_BACK,
        f"{(unsearchable / 'SKILL.md').relative_to(project_root)}: {os.strerror(13)}",
        f"{unlisted.relative_to(project_root)}: {os.strerror(13)}",
    ]


def test_a_left_out_file_and_a_fifo_that_changed_are_named(project_root: Path) -> None:
    paths = _composed(project_root)
    skills = project_root / ".claude" / "skills"
    big = skills / "openphysics-big.md"
    with open(big, "wb") as handle:
        handle.truncate(_harness_files.MAX_BYTES + 1)
    pipe = _skill_dir(project_root) / "pipe"
    os.mkfifo(pipe)
    snapshot = _snapshot(paths)
    assert big in snapshot.left_out and pipe in snapshot.others

    _restore_adapter_outputs(paths, snapshot)

    big.unlink()
    pipe.unlink()
    pipe.write_text("now a regular file\n", encoding="utf-8")
    lines = _restore_error(paths, snapshot)
    assert lines == [
        _NOT_PUT_BACK,
        f"{pipe.relative_to(project_root)}: {_CHANGED}",
        f"{big.relative_to(project_root)}: larger than 16 MiB",
    ]
    assert pipe.read_text(encoding="utf-8") == "now a regular file\n"


@pytest.mark.parametrize("changes", [1, 2], ids=["once", "twice"])
def test_a_rewrite_that_meets_a_file_changed_meanwhile_tries_once_more(
    project_root: Path, monkeypatch: pytest.MonkeyPatch, changes: int
) -> None:
    paths = _composed(project_root)
    snapshot = _snapshot(paths)
    ambient = project_root / _AMBIENT
    ambient.write_bytes(b"regenerated\n")
    real = _harness_files.replace_bytes
    calls: list[Path] = []

    def changed_meanwhile(path, data, *, expected, mode=None):  # type: ignore[no-untyped-def]
        calls.append(Path(path))
        if len(calls) <= changes:
            return _harness_files.Cannot(
                _harness_files.CHANGED,
                Path(path),
                _harness_files.ChangedError(11, _harness_files.CHANGED_REASON, os.fspath(path)),
            )
        return real(path, data, expected=expected, mode=mode)

    monkeypatch.setattr(_harness_files, "replace_bytes", changed_meanwhile)
    if changes == 1:
        _restore_adapter_outputs(paths, snapshot)
        assert ambient.read_bytes() == snapshot[ambient]
    else:
        lines = _restore_error(paths, snapshot)
        assert lines[:2] == [
            _NOT_PUT_BACK,
            f"{_AMBIENT.as_posix()}: {_harness_files.CHANGED_REASON}",
        ]
        assert ambient.read_bytes() == b"regenerated\n"
    # The copy of the earlier bytes is written through the same write.
    backup = project_root / ".openphysics" / "upgrade-backup"
    assert [path for path in calls if backup not in path.parents] == [ambient, ambient]


def test_a_link_a_regeneration_only_removes_is_recorded_as_a_link_alone(
    project_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = _init(project_root)
    edited = _edit(project_root / _AMBIENT)
    live = tmp_path / "live.log"
    live.write_text("line 1\n", encoding="utf-8")
    notes = _skill_dir(project_root) / "notes.md"
    notes.symlink_to(live)
    flat = project_root / ".claude" / "skills" / "openphysics-old.md"
    flat.symlink_to(live)
    snapshot = _snapshot(ProjectPaths(project_root))
    assert {notes, flat} <= set(snapshot.links)
    assert notes not in snapshot and flat not in snapshot
    flat.unlink()
    _after_the_regeneration(
        monkeypatch, lambda: live.write_text("line 1\nline 2 of another program\n", encoding="utf-8")
    )

    response = client.post("/project/upgrade", json={})

    assert response.status_code == 200
    assert response.json()["blocked"] is True
    assert live.read_text(encoding="utf-8") == "line 1\nline 2 of another program\n"
    assert notes.is_symlink()
    assert (project_root / _AMBIENT).read_text(encoding="utf-8") == edited


def test_drift_and_the_restore_go_through_a_link_to_a_regular_file(
    project_root: Path, tmp_path: Path
) -> None:
    client = _init(project_root)
    ambient = project_root / _AMBIENT
    outside = tmp_path / "ambient.md"
    outside.write_bytes(ambient.read_bytes())
    ambient.unlink()
    ambient.symlink_to(outside)
    edited = _edit(outside)

    response = client.post("/project/upgrade", json={})

    assert response.status_code == 200
    body = response.json()
    assert body["blocked"] is True
    assert body["drift"] == [_AMBIENT.as_posix()]
    assert ambient.is_symlink() and os.readlink(ambient) == str(outside)
    assert outside.read_text(encoding="utf-8") == edited


@pytest.mark.parametrize("swapped", ["skill directory", "skill location"])
def test_a_directory_swapped_for_a_link_meanwhile_is_left_and_named(
    project_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, swapped: str
) -> None:
    client = _init(project_root)
    edited = _edit(project_root / _AMBIENT)
    skill = _skill_dir(project_root)
    moved = skill if swapped == "skill directory" else skill.parent
    theirs = tmp_path / "theirs"
    person = theirs if swapped == "skill directory" else theirs / skill.name
    person.mkdir(parents=True)
    (person / "SKILL.md").write_text("the person's own\n", encoding="utf-8")
    (person / "notes.md").write_text("theirs\n", encoding="utf-8")

    def swap() -> None:
        shutil.move(moved, tmp_path / "moved")
        moved.symlink_to(theirs)

    _after_the_regeneration(monkeypatch, swap)
    response = client.post("/project/upgrade", json={})

    assert response.status_code == 400
    lines = response.json()["detail"].split("\n")
    assert lines[-3:-1] == [_NOT_PUT_BACK, f"{moved.relative_to(project_root)}: {_CHANGED}"]
    _copied(project_root, lines[-1])
    assert (person / "SKILL.md").read_text(encoding="utf-8") == "the person's own\n"
    assert (person / "notes.md").read_text(encoding="utf-8") == "theirs\n"
    assert (project_root / _AMBIENT).read_text(encoding="utf-8") == edited


def test_a_blocked_upgrade_removes_the_directories_its_regeneration_made(
    project_root: Path,
) -> None:
    client = _init(project_root)
    _edit(project_root / _AMBIENT)
    skill = _skill_dir(project_root)
    shutil.rmtree(skill)

    response = client.post("/project/upgrade", json={})

    assert response.status_code == 200
    assert response.json()["blocked"] is True
    assert not os.path.lexists(skill)


def test_the_kept_backup_copy_holds_the_files_the_regeneration_removed(
    project_root: Path,
) -> None:
    client = _init(project_root)
    _edit(project_root / _AMBIENT)
    stale = project_root / ".claude" / "skills" / "openphysics-stale" / "SKILL.md"
    stale.parent.mkdir()
    stale.write_text("a stale skill the person had edited\n", encoding="utf-8")
    agent = project_root / ".claude" / "agents" / "openphysics-stale.md"
    agent.write_text("---\nname: openphysics-stale\n---\nthe person's agent\n", encoding="utf-8")

    response = client.post("/project/upgrade", json={"backup": True})

    assert response.status_code == 200
    body = response.json()
    assert not stale.exists() and not agent.exists()
    kept = project_root / body["backup_dir"]
    copied = {path.relative_to(kept).as_posix() for path in kept.rglob("*") if path.is_file()}
    removed = {
        ".claude/skills/openphysics-stale/SKILL.md",
        ".claude/agents/openphysics-stale.md",
    }
    assert copied == {_AMBIENT.as_posix(), *removed}
    assert set(body["backup"]) == copied
    assert (kept / ".claude/skills/openphysics-stale/SKILL.md").read_text(
        encoding="utf-8"
    ) == "a stale skill the person had edited\n"


def test_a_backup_copy_is_kept_where_the_regeneration_removed_files_and_nothing_drifted(
    project_root: Path,
) -> None:
    client = _init(project_root)
    stale = project_root / ".claude" / "skills" / "openphysics-stale" / "SKILL.md"
    stale.parent.mkdir()
    stale.write_text("a stale skill the person had edited\n", encoding="utf-8")
    agent = project_root / ".claude" / "agents" / "openphysics-stale.md"
    agent.write_text("---\nname: openphysics-stale\n---\nthe person's agent\n", encoding="utf-8")

    response = client.post("/project/upgrade", json={"backup": True})

    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is True and body["drift"] == []
    assert not stale.exists() and not agent.exists()
    removed = [".claude/agents/openphysics-stale.md", ".claude/skills/openphysics-stale/SKILL.md"]
    assert body["backup"] == removed
    kept = project_root / body["backup_dir"]
    assert kept.parent == project_root / ".openphysics" / "upgrade-backup"
    assert sorted(
        path.relative_to(kept).as_posix() for path in kept.rglob("*") if path.is_file()
    ) == removed
    assert (kept / removed[1]).read_text(encoding="utf-8") == "a stale skill the person had edited\n"


def test_guard_a_backup_upgrade_that_drifts_and_removes_nothing_keeps_no_copy(
    project_root: Path,
) -> None:
    """A guard: the tree before the second fix round kept no copy here either."""
    client = _init(project_root)

    response = client.post("/project/upgrade", json={"backup": True})

    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is True and body["drift"] == []
    assert body["backup_dir"] is None and body["backup"] == []
    staged = project_root / ".openphysics" / "upgrade-backup"
    assert not staged.exists() or not any(staged.iterdir())


def test_guard_two_backup_upgrades_in_one_second_keep_two_copies(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A guard: the tree before the second fix round took two directories too."""
    from datetime import UTC, datetime

    import openphysics.service as service_module

    class OneSecond(datetime):
        @classmethod
        def now(cls, tz=None):  # type: ignore[no-untyped-def, override]
            return datetime(2026, 12, 4, 12, 0, 0, tzinfo=UTC)

    monkeypatch.setattr(service_module, "datetime", OneSecond)
    client = _init(project_root)
    ambient = project_root / _AMBIENT
    first_edit = _edit(ambient)
    first = client.post("/project/upgrade", json={"backup": True}).json()
    second_edit = _edit(ambient)
    second = client.post("/project/upgrade", json={"backup": True}).json()

    assert first["backup_dir"] == ".openphysics/upgrade-backup/20261204T120000Z"
    assert second["backup_dir"] == ".openphysics/upgrade-backup/20261204T120000Z-1"
    assert (project_root / first["backup_dir"] / _AMBIENT).read_text(encoding="utf-8") == first_edit
    assert (project_root / second["backup_dir"] / _AMBIENT).read_text(
        encoding="utf-8"
    ) == second_edit


@pytest.mark.skipif(_ROOT, reason="needs a directory the user cannot write")
def test_a_backup_copy_that_cannot_be_pruned_is_kept_and_named_with_what_it_holds(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = _init(project_root)
    edited = _edit(project_root / _AMBIENT)
    held_back: list[Path] = []

    def lock_a_staged_directory() -> None:
        stamp = next((project_root / ".openphysics" / "upgrade-backup").iterdir())
        agents = stamp / ".openphysics" / "agents" / "claude_code"
        agents.chmod(0o555)
        held_back.append(agents)

    _after_the_regeneration(monkeypatch, lock_a_staged_directory)
    try:
        response = client.post("/project/upgrade", json={"backup": True})
    finally:
        for directory in held_back:
            directory.chmod(0o755)

    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is True and body["drift"] == [_AMBIENT.as_posix()]
    kept = project_root / body["backup_dir"]
    held = sorted(
        str(path.relative_to(kept)) for path in kept.rglob("*") if path.is_file()
    )
    assert body["backup"] == held
    assert body["warnings"] == [
        f"The upgrade could not finish pruning the copy at {body['backup_dir']}."
    ]
    assert _AMBIENT.as_posix() in held
    assert any(name.startswith(".openphysics/agents/claude_code/") for name in held)
    assert (kept / _AMBIENT).read_text(encoding="utf-8") == edited
    assert "<!-- USER HAND EDIT -->" not in (project_root / _AMBIENT).read_text(encoding="utf-8")


@pytest.mark.skipif(_ROOT, reason="needs a directory the user cannot write")
@pytest.mark.parametrize("render_failed", [False, True])
def test_a_backup_copy_that_cannot_be_discarded_is_named_in_the_answer(
    project_root: Path, monkeypatch: pytest.MonkeyPatch, render_failed: bool
) -> None:
    client = _init(project_root)
    staged = project_root / ".openphysics" / "upgrade-backup"
    locked = []
    real = generate_module._RENDERERS["claude_code"]

    def render_then_lock_the_copy(*args, **kwargs):
        result = real(*args, **kwargs)
        directory = next(staged.iterdir()) / _AMBIENT.parent
        directory.chmod(0o555)
        locked.append(directory)
        if render_failed:
            raise OpenPhysicsError("injected render failure")
        return result

    monkeypatch.setitem(generate_module._RENDERERS, "claude_code", render_then_lock_the_copy)
    try:
        response = client.post("/project/upgrade", json={"backup": True})
    finally:
        for directory in locked:
            directory.chmod(0o755)

    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is not render_failed
    (copy,) = staged.iterdir()
    assert body["backup_dir"] == str(copy.relative_to(project_root))
    assert body["backup"] == [_AMBIENT.as_posix()]
    assert body["warnings"] == [
        f"The upgrade could not discard the copy at {body['backup_dir']}."
    ]
    assert (copy / _AMBIENT).is_file()


# --- modes, and a copy that cannot be written ------------------------------------


def _modes(directory: Path) -> dict[str, int]:
    return {
        path.relative_to(directory).as_posix(): stat.S_IMODE(os.stat(path).st_mode)
        for path in directory.rglob("*")
        if path.is_file()
    }


def test_the_kept_backup_copy_takes_each_files_mode(project_root: Path) -> None:
    client = _init(project_root)
    ambient = project_root / _AMBIENT
    _edit(ambient)
    ambient.chmod(0o600)
    stale = project_root / ".claude" / "skills" / "openphysics-stale" / "SKILL.md"
    stale.parent.mkdir()
    stale.write_text("a private stale skill\n", encoding="utf-8")
    stale.chmod(0o640)

    response = client.post("/project/upgrade", json={"backup": True})

    assert response.status_code == 200
    kept = project_root / response.json()["backup_dir"]
    assert _modes(kept) == {
        _AMBIENT.as_posix(): 0o600,
        ".claude/skills/openphysics-stale/SKILL.md": 0o640,
    }


@pytest.mark.skipif(_ROOT, reason="needs a file the user cannot write")
def test_the_copy_of_what_a_restore_could_not_put_back_takes_its_files_mode(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _init(project_root)
    ambient = project_root / _AMBIENT
    _edit(ambient)
    ambient.chmod(0o600)
    _after_the_regeneration(monkeypatch, lambda: ambient.chmod(0o400))
    try:
        with pytest.raises(UpgradeRestoreError) as raised:
            BackendService(project_root).upgrade_project()
    finally:
        ambient.chmod(0o600)
    copy = _copied(project_root, str(raised.value).split("\n")[-1])
    assert _modes(copy) == {_AMBIENT.as_posix(): 0o600}


def test_a_directory_the_restore_makes_again_takes_the_mode_it_had(
    project_root: Path,
) -> None:
    client = _init(project_root)
    _edit(project_root / _AMBIENT)
    stale = project_root / ".claude" / "skills" / "openphysics-stale"
    stale.mkdir()
    (stale / "SKILL.md").write_text("a stale skill\n", encoding="utf-8")
    stale.chmod(0o750)

    response = client.post("/project/upgrade", json={})

    assert response.status_code == 200
    assert response.json()["blocked"] is True
    assert (stale / "SKILL.md").read_text(encoding="utf-8") == "a stale skill\n"
    assert stat.S_IMODE(os.stat(stale).st_mode) == 0o750


@pytest.mark.skipif(_ROOT, reason="needs a directory the user cannot write")
def test_a_restore_fills_read_only_directories_before_setting_their_modes(
    project_root: Path,
) -> None:
    paths = _composed(project_root)
    outer = project_root / _AMBIENT.parent / "outer"
    inner = outer / "inner"
    inner.mkdir(parents=True)
    for name in ("first.md", "second.md"):
        (inner / name).write_text(name, encoding="utf-8")
    inner.chmod(0o550)
    outer.chmod(0o555)
    snapshot = _snapshot(paths)
    inner.chmod(0o700)
    outer.chmod(0o700)
    shutil.rmtree(outer)

    try:
        _restore_adapter_outputs(paths, snapshot)
        assert stat.S_IMODE(outer.stat().st_mode) == 0o555
        assert stat.S_IMODE(inner.stat().st_mode) == 0o550
        for name in ("first.md", "second.md"):
            assert (inner / name).read_text(encoding="utf-8") == name
    finally:
        if outer.exists():
            outer.chmod(0o700)
        if inner.exists():
            inner.chmod(0o700)


_NOT_COPIED = "No copy of these files as they were before the upgrade could be written."


@pytest.mark.skipif(_ROOT, reason="needs a file the user cannot write")
def test_a_restore_whose_copy_cannot_be_written_says_so(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _init(project_root)
    ambient = project_root / _AMBIENT
    _edit(ambient)
    base = project_root / ".openphysics" / "upgrade-backup"
    base.write_text("a person's file\n", encoding="utf-8")
    _render_then_raise(monkeypatch, KeyError("a defect"), lambda: ambient.chmod(0o444))
    try:
        with pytest.raises(UpgradeRestoreError) as raised:
            BackendService(project_root).upgrade_project()
    finally:
        ambient.chmod(0o644)

    assert str(raised.value).split("\n") == [
        _ERROR_LEAD,
        "  - KeyError: 'a defect'",
        _NOT_PUT_BACK,
        f"{_AMBIENT.as_posix()}: {os.strerror(13)}",
        _NOT_COPIED,
    ]
    assert base.read_text(encoding="utf-8") == "a person's file\n"


@pytest.mark.skipif(_ROOT, reason="needs a file the user cannot write")
def test_a_copy_of_earlier_bytes_that_fails_partway_leaves_no_copy_and_names_none(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _init(project_root)
    ambient = project_root / _AMBIENT
    skill = _skill_dir(project_root) / "SKILL.md"
    _edit(ambient)
    _edit(skill)
    base = project_root / ".openphysics" / "upgrade-backup"
    real = _harness_files.replace_bytes
    copies: list[Path] = []

    def the_second_copy_fails(path, data, *, expected, mode=None):  # type: ignore[no-untyped-def]
        if base in Path(path).parents:
            copies.append(Path(path))
            if len(copies) == 2:
                return _harness_files.Cannot(
                    _harness_files.REFUSED,
                    Path(path),
                    OSError(28, "No space left on device", os.fspath(path)),
                )
        return real(path, data, expected=expected, mode=mode)

    def lock_both() -> None:
        ambient.chmod(0o444)
        skill.chmod(0o444)
        monkeypatch.setattr(_harness_files, "replace_bytes", the_second_copy_fails)

    _after_the_regeneration(monkeypatch, lock_both)
    try:
        with pytest.raises(UpgradeRestoreError) as raised:
            BackendService(project_root).upgrade_project()
    finally:
        ambient.chmod(0o644)
        skill.chmod(0o644)

    assert len(copies) == 2
    lines = str(raised.value).split("\n")
    assert lines[-1] == _NOT_COPIED
    assert not any(line.startswith("A copy of these files") for line in lines)
    assert not base.exists() or not any(base.iterdir())


def test_guard_a_directory_that_was_there_at_the_snapshot_stays_where_the_restore_empties_it(
    project_root: Path,
) -> None:
    """A guard: the tree before the second fix round left it too."""
    paths = _composed(project_root)
    empty = project_root / ".claude" / "skills" / "openphysics-empty"
    empty.mkdir()
    snapshot = _snapshot(paths)
    (empty / "SKILL.md").write_text("made by the regeneration\n", encoding="utf-8")

    _restore_adapter_outputs(paths, snapshot)

    assert not (empty / "SKILL.md").exists()
    assert empty.is_dir()


@pytest.mark.skipif(_ROOT, reason="needs a file the user cannot write")
@pytest.mark.parametrize("backup", [False, True], ids=["plain", "backup"])
def test_guard_a_harness_that_failed_to_render_leads_a_failed_restore_and_its_copy_is_named(
    project_root: Path, monkeypatch: pytest.MonkeyPatch, backup: bool
) -> None:
    """A guard: the tree before the second fix round answered so too."""
    from openphysics.errors import OpenPhysicsError

    client = _init(project_root)
    ambient = project_root / _AMBIENT
    edited = _edit(ambient)
    real = generate_module._RENDERERS["claude_code"]

    def render_then_lock(*args, **kwargs):  # type: ignore[no-untyped-def]
        result = real(*args, **kwargs)
        ambient.chmod(0o444)
        return result

    def refuse(*args, **kwargs):  # type: ignore[no-untyped-def]
        raise OpenPhysicsError("refused")

    monkeypatch.setitem(generate_module._RENDERERS, "claude_code", render_then_lock)
    monkeypatch.setitem(generate_module._RENDERERS, "codex", refuse)
    try:
        response = client.post(
            "/project/upgrade", json={"backup": backup, "harnesses": ["claude_code", "codex"]}
        )
    finally:
        ambient.chmod(0o644)

    assert response.status_code == 400
    lines = response.json()["detail"].split("\n")
    assert lines[:-1] == [
        "A harness failed to render:",
        "  - codex: the render failed: refused",
        _NOT_PUT_BACK,
        f"{_AMBIENT.as_posix()}: {os.strerror(13)}",
    ]
    if backup:
        assert lines[-1].startswith(_STAGE_KEPT) and lines[-1].endswith(".")
        kept = project_root / lines[-1][len(_STAGE_KEPT) : -1]
        assert (kept / ".claude" / "settings.json").is_file()
    else:
        kept = _copied(project_root, lines[-1])
    assert (kept / _AMBIENT).read_text(encoding="utf-8") == edited
