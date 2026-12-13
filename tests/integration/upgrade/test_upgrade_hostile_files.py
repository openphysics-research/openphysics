"""``openphysics upgrade`` over harness files it cannot read: a named pipe, a
link to a device, a link to a sparse file over the harness-file module's bound,
a regular file over it, and a root ``AGENTS.md`` and ``CLAUDE.md`` over it.

In a skill directory of OpenPhysics's, the snapshot, the ``--backup`` staging
and a drift-blocked restore return, hold none of their bytes, raise nothing,
and leave each where it stands; a link there, which a regeneration only ever
removes, is never read through; in a directory of the person's beside it they
are never read, and neither is ``AGENTS.md``, which a Claude Code
regeneration does not write. A write of the restore that fails is raised as
an error that names the file, and a ``--backup`` copy that cannot be written
is refused with its path, the partial copy removed and nothing changed; and a
project config the Codex adapter cannot read is a ``manual`` target that
fails no harness.
"""

from __future__ import annotations

import os
import stat
import threading
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from openphysics.adapters import regenerate
from openphysics.daemon import create_app
from openphysics.project import ProjectPaths
from openphysics.providers import _harness_files
from openphysics.service import (
    BackendService,
    UpgradeRestoreError,
    _restore_adapter_outputs,
    _snapshot_adapter_outputs,
)

STEP1_CLAUDE = {"provider": "claude_code", "assistant_orchestrator": "split"}

_GENERATED_AMBIENT = Path(".openphysics") / "generated" / "claude_code" / "CLAUDE.md"
_OVER = _harness_files.MAX_BYTES + 1

pytestmark = pytest.mark.skipif(
    os.name != "posix" or not Path("/dev/zero").exists(),
    reason="named pipes, links and /dev/zero are POSIX here",
)

needs_unwritable = pytest.mark.skipif(
    os.name == "posix" and os.geteuid() == 0, reason="needs a file the user cannot write or read"
)

_HARNESSES = ("claude_code",)


def _init(project_root: Path) -> TestClient:
    client = TestClient(create_app(project_root=project_root))
    assert client.post("/project/initialize", json=STEP1_CLAUDE).status_code == 200
    return client


def _sparse(path: Path, size: int = _OVER) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "wb") as handle:
        handle.truncate(size)
    return path


def _skill_dir(project_root: Path) -> Path:
    """A skill directory of OpenPhysics's that the regeneration keeps."""
    return sorted(
        entry
        for entry in (project_root / ".claude" / "skills").iterdir()
        if entry.name.startswith("openphysics-") and entry.is_dir()
    )[0]


def _hostile(project_root: Path, tmp_path: Path) -> dict[str, Path]:
    """The files the upgrade cannot read, by name: in a skill directory of
    OpenPhysics's, where they are of the surface, and in the person's own
    beside it (``mine_``), where they are not."""
    files: dict[str, Path] = {
        "claude_md": _sparse(project_root / "CLAUDE.md"),
        "agents_md": _sparse(project_root / "AGENTS.md"),
    }
    mine = project_root / ".claude" / "skills" / "mine"
    mine.mkdir(parents=True, exist_ok=True)
    big_target = _sparse(tmp_path / "elsewhere" / "big.bin")
    for prefix, directory in (("", _skill_dir(project_root)), ("mine_", mine)):
        pipe = directory / "pipe"
        os.mkfifo(pipe)
        zero = directory / "zero"
        zero.symlink_to("/dev/zero")
        big_link = directory / "big-link.bin"
        big_link.symlink_to(big_target)
        files[f"{prefix}pipe"] = pipe
        files[f"{prefix}zero"] = zero
        files[f"{prefix}big_link"] = big_link
        files[f"{prefix}big"] = _sparse(directory / "data.bin")
    return files


def _standing(files: dict[str, Path]) -> None:
    for prefix in ("", "mine_"):
        assert stat.S_ISFIFO(os.lstat(files[f"{prefix}pipe"]).st_mode)
        zero = files[f"{prefix}zero"]
        assert zero.is_symlink() and os.readlink(zero) == "/dev/zero"
        assert files[f"{prefix}big_link"].is_symlink()
        assert files[f"{prefix}big_link"].stat().st_size == _OVER
        assert files[f"{prefix}big"].stat().st_size == _OVER
    assert files["claude_md"].stat().st_size == _OVER
    assert files["agents_md"].stat().st_size == _OVER


def _call_within(seconds: float, call):
    outcome: dict[str, object] = {}

    def run() -> None:
        try:
            outcome["value"] = call()
        except BaseException as exc:  # pragma: no cover - reported below
            outcome["error"] = exc

    worker = threading.Thread(target=run, daemon=True)
    worker.start()
    worker.join(seconds)
    assert not worker.is_alive(), f"did not return within {seconds} s"
    if "error" in outcome:
        raise outcome["error"]  # type: ignore[misc]
    return outcome["value"]


def test_the_snapshot_holds_none_of_them_and_the_restore_leaves_them(
    project_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _init(project_root)
    files = _hostile(project_root, tmp_path)
    paths = ProjectPaths(project_root)
    read: list[Path] = []
    real_read = _harness_files.read_bytes

    def reading(path):  # type: ignore[no-untyped-def]
        read.append(Path(path))
        return real_read(path)

    monkeypatch.setattr(_harness_files, "read_bytes", reading)
    snapshot = _call_within(
        60, lambda: _snapshot_adapter_outputs(paths, harnesses=_HARNESSES)
    )
    for path in files.values():
        assert path not in snapshot
    assert {files["big"], files["claude_md"]} <= set(snapshot.left_out)
    assert not snapshot.recorded(files["agents_md"])
    assert files["pipe"] in snapshot.others
    assert {files["zero"], files["big_link"]} <= set(snapshot.links)
    # A link in a skill directory is only ever removed: what it leads to is
    # never read.
    assert files["big_link"] not in snapshot.left_out
    assert not {files["zero"], files["big_link"]} & set(read)
    # The snapshot is still the mapping it is.
    assert all(isinstance(data, bytes) for data in snapshot.values())
    _call_within(60, lambda: _restore_adapter_outputs(paths, snapshot))
    monkeypatch.undo()
    _standing(files)
    # What is not of the surface is never read.
    mine = project_root / ".claude" / "skills" / "mine"
    assert not [path for path in read if mine in path.parents]
    assert files["agents_md"] not in read


def test_a_drift_blocked_upgrade_leaves_them_where_they_stand(
    project_root: Path, tmp_path: Path
) -> None:
    client = _init(project_root)
    files = _hostile(project_root, tmp_path)
    ambient = project_root / _GENERATED_AMBIENT
    edited = ambient.read_text(encoding="utf-8") + "\n<!-- USER HAND EDIT -->\n"
    ambient.write_text(edited, encoding="utf-8")

    response = _call_within(120, lambda: client.post("/project/upgrade", json={}))

    assert response.status_code == 200
    body = response.json()
    assert body["blocked"] is True
    assert str(_GENERATED_AMBIENT) in body["drift"]
    assert ambient.read_text(encoding="utf-8") == edited
    _standing(files)


def test_the_backup_staging_holds_none_of_them(project_root: Path, tmp_path: Path) -> None:
    client = _init(project_root)
    files = _hostile(project_root, tmp_path)
    ambient = project_root / _GENERATED_AMBIENT
    ambient.write_text(
        ambient.read_text(encoding="utf-8") + "\n<!-- USER HAND EDIT -->\n", encoding="utf-8"
    )

    response = _call_within(120, lambda: client.post("/project/upgrade", json={"backup": True}))

    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is True
    backup_dir = project_root / body["backup_dir"]
    staged = {path.relative_to(backup_dir) for path in backup_dir.rglob("*") if path.is_file()}
    assert staged == {_GENERATED_AMBIENT}
    _standing(files)


@needs_unwritable
def test_a_restore_whose_rewrite_fails_raises(project_root: Path) -> None:
    _init(project_root)
    paths = ProjectPaths(project_root)
    ambient = project_root / _GENERATED_AMBIENT
    snapshot = _snapshot_adapter_outputs(paths, harnesses=_HARNESSES)
    assert ambient in snapshot
    ambient.write_text("regenerated\n", encoding="utf-8")
    ambient.chmod(0o444)
    try:
        with pytest.raises(UpgradeRestoreError) as raised:
            _call_within(60, lambda: _restore_adapter_outputs(paths, snapshot))
    finally:
        ambient.chmod(0o644)
    lines = str(raised.value).split("\n")
    assert lines[:2] == [
        "The upgrade could not put these files back as they were:",
        f"{_GENERATED_AMBIENT}: {os.strerror(13)}",
    ]
    assert lines[2].startswith(
        "A copy of these files as they were before the upgrade is in .openphysics/upgrade-backup/"
    )
    assert len(lines) == 3


@needs_unwritable
def test_a_drift_blocked_upgrade_whose_restore_fails_raises(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The regenerated file cannot be put back: the upgrade raises an error
    that names it rather than answer that nothing was changed over a tree it
    left regenerated."""
    import openphysics.adapters as adapters_module

    _init(project_root)
    ambient = project_root / _GENERATED_AMBIENT
    edited = ambient.read_text(encoding="utf-8") + "\n<!-- USER HAND EDIT -->\n"
    ambient.write_text(edited, encoding="utf-8")
    real_regenerate = adapters_module.regenerate

    def regenerate_then_lock(*args, **kwargs):
        result = real_regenerate(*args, **kwargs)
        ambient.chmod(0o444)
        return result

    monkeypatch.setattr(adapters_module, "regenerate", regenerate_then_lock)
    try:
        with pytest.raises(UpgradeRestoreError) as raised:
            _call_within(120, lambda: BackendService(project_root).upgrade_project())
    finally:
        ambient.chmod(0o644)
    assert f"\n{_GENERATED_AMBIENT}: {os.strerror(13)}\n" in raised.value.args[0]
    assert ambient.read_text(encoding="utf-8") != edited


def test_a_backup_staging_that_fails_is_refused_with_its_path(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A staged copy that cannot be written is refused before the
    regeneration with its path and the system's reason, the partial copy
    removed and the tree left as it stood."""
    client = _init(project_root)
    ambient = project_root / _GENERATED_AMBIENT
    edited = ambient.read_text(encoding="utf-8") + "\n<!-- USER HAND EDIT -->\n"
    ambient.write_text(edited, encoding="utf-8")
    backup_dir = project_root / ".openphysics" / "upgrade-backup"
    real_replace_bytes = _harness_files.replace_bytes

    written: list[Path] = []

    def refusing_the_backup(path, data, *, expected, mode=None):
        if backup_dir in Path(path).parents:
            written.append(Path(path))
            if len(written) == 5:
                return _harness_files.Cannot(
                    _harness_files.REFUSED,
                    Path(path),
                    OSError(28, "No space left on device", os.fspath(path)),
                )
        return real_replace_bytes(path, data, expected=expected, mode=mode)

    monkeypatch.setattr(_harness_files, "replace_bytes", refusing_the_backup)
    response = _call_within(120, lambda: client.post("/project/upgrade", json={"backup": True}))

    assert response.status_code == 400
    failed = written[-1].relative_to(project_root)
    assert response.json()["detail"] == (
        f"The copy for --backup could not be written at {failed}: "
        "No space left on device. Nothing was changed."
    )
    assert not backup_dir.exists()
    assert ambient.read_text(encoding="utf-8") == edited


@needs_unwritable
def test_an_upgrade_over_a_codex_config_it_cannot_read_succeeds_with_the_target_manual(
    project_root: Path,
) -> None:
    client = TestClient(create_app(project_root=project_root))
    assert (
        client.post(
            "/project/initialize",
            json={"provider": "codex", "assistant_orchestrator": "split"},
        ).status_code
        == 200
    )
    config = project_root / ".codex" / "config.toml"
    before = config.read_bytes()
    config.chmod(0)
    try:
        body = _call_within(120, lambda: client.post("/project/upgrade", json={})).json()
        settings = ProjectPaths(project_root).load_config()
        rendered = _call_within(
            120,
            lambda: regenerate(
                project_root,
                staff=settings["staff"],
                capabilities=settings["capabilities"],
                harnesses=("codex",),
            ),
        )
    finally:
        config.chmod(0o644)
    assert body["ok"] is True, body
    assert body["blocked"] is False
    assert str(config.relative_to(project_root)) not in body["regenerated"]
    per = rendered.per_harness["codex"]
    assert per.diagnostics == []
    routing = {target.target_id: target for target in per.targets}["codex.project_mcp_routing"]
    assert routing.write_policy == "manual"
    assert str(config) not in per.written_files
    assert config.read_bytes() == before
