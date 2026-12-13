"""An install renders the guidance file from the rows (sharing.md §"Installing
Pull and Move Base", step 4).

The file is a projection of the `project_guidance_entries` rows. An install
whose commit wrote or deleted a guidance entry renders it once its journal is
replayed and before its marker clears; a rendering that fails is logged as its
own and the install answers as its replay did; a stop inside it leaves the
marker in `finishing`, and the recovery that finishes the install renders.

Every scenario runs through real workspaces sharing one origin folder.
"""

from __future__ import annotations

import errno
import os
from pathlib import Path
from typing import Any

import pytest

from openphysics.errors import InstallIncompleteError
from openphysics.render.guidance_md import render_guidance_markdown
from openphysics.sharing import operations
from openphysics.sharing.install import recover_install, staging_root
from openphysics.store import OpenPhysicsStore, ensure_project

from install_lab import Share
from sharing_lab import goal, node, write


def _entry(entry_id: str, content: str, **fields: Any) -> dict[str, Any]:
    return {"id": entry_id, "enabled": True, "content": content, **fields}


def _rendered(store: OpenPhysicsStore) -> bytes:
    """The file's bytes as the enabled rows render, in their order."""
    enabled = [entry for entry in store.get_project_guidance()["entries"] if entry["enabled"]]
    return render_guidance_markdown(
        [(entry["title"], entry["content"]) for entry in enabled]
    ).encode("utf-8")


def _file(store: OpenPhysicsStore) -> bytes | None:
    path = store.paths.project_guidance_path
    return path.read_bytes() if path.exists() else None


def _logged(monkeypatch: pytest.MonkeyPatch, store: OpenPhysicsStore) -> list[tuple[str, str]]:
    logged: list[tuple[str, str]] = []
    real = store.logger.warning

    def record(component: str, event: str, message: str, **kwargs: Any) -> Any:
        logged.append((component, event))
        return real(component, event, message, **kwargs)

    monkeypatch.setattr(store.logger, "warning", record)
    return logged


def test_a_pull_that_adds_entries_renders_them(tmp_path: Path) -> None:
    share = Share(tmp_path)
    ours, theirs = share.workspace("ours"), share.workspace("theirs")
    theirs.update_project_guidance(
        [_entry("units", "Use natural units."), _entry("cite", "Cite the paper.")], actor="human"
    )

    share.pull(ours, share.push(theirs))

    assert _file(ours) == _rendered(ours)
    assert b"Use natural units." in _file(ours) and b"Cite the paper." in _file(ours)


def test_a_pull_that_brings_an_edit_renders_it(tmp_path: Path) -> None:
    share = Share(tmp_path)
    ours, theirs = share.workspace("ours"), share.workspace("theirs")
    theirs.update_project_guidance([_entry("units", "Use natural units.")], actor="human")
    share.pull(ours, share.push(theirs))
    theirs.update_project_guidance([_entry("units", "Use SI units.")], actor="human")

    share.pull(ours, share.push(theirs))

    assert _file(ours) == _rendered(ours)
    assert b"Use SI units." in _file(ours) and b"natural" not in _file(ours)


def test_a_pull_that_disables_an_entry_leaves_it_out(tmp_path: Path) -> None:
    share = Share(tmp_path)
    ours, theirs = share.workspace("ours"), share.workspace("theirs")
    theirs.update_project_guidance([_entry("one", "One."), _entry("two", "Two.")], actor="human")
    share.pull(ours, share.push(theirs))
    theirs.update_project_guidance([_entry("one", "One.", enabled=False)], actor="human")

    share.pull(ours, share.push(theirs))

    assert _file(ours) == _rendered(ours)
    assert b"One." not in _file(ours) and b"Two." in _file(ours)


def test_a_pull_whose_result_deletes_an_entry_leaves_it_out(tmp_path: Path) -> None:
    share = Share(tmp_path)
    ours, theirs = share.workspace("ours"), share.workspace("theirs")
    theirs.update_project_guidance([_entry("one", "One."), _entry("two", "Two.")], actor="human")
    share.pull(ours, share.push(theirs))
    theirs.update_project_guidance([], delete=["one"], actor="human")
    preview = share.preview_pull(ours, share.push(theirs))

    answered = operations.apply_preview(
        ours, ours.paths, preview, {choice: "deleted" for choice in preview.plan.unresolved}
    )

    assert answered is None
    assert [entry["id"] for entry in ours.get_project_guidance()["entries"]] == ["two"]
    assert _file(ours) == _rendered(ours)
    assert b"One." not in _file(ours)


def test_a_move_base_renders_the_entries_it_adopts(tmp_path: Path) -> None:
    share = Share(tmp_path)
    ours, theirs = share.workspace("ours"), share.workspace("theirs")
    theirs.update_project_guidance([_entry("one", "One.")], actor="human")
    share.pull(ours, share.push(theirs))
    theirs.update_project_guidance([_entry("one", "Uno.")], actor="human")

    share.move_base(ours, share.push(theirs))

    assert _file(ours) == _rendered(ours)
    assert b"Uno." in _file(ours)


def test_a_restore_renders_the_entries_it_brings(tmp_path: Path) -> None:
    share = Share(tmp_path, audience="personal")
    home = share.workspace("home")
    home.update_project_guidance([_entry("kept", "Restored guidance.")], actor="human")
    checkpoint = share.push(home)
    fresh = ensure_project(tmp_path / "fresh")

    operations.restore_workspace(fresh, fresh.paths, share.origin.root, checkpoint)

    assert _file(fresh) == _rendered(fresh)
    assert b"Restored guidance." in _file(fresh)


def test_a_pull_that_writes_no_guidance_entry_leaves_a_missing_file_missing(
    tmp_path: Path,
) -> None:
    """Guard: the file is rendered where the install wrote or deleted an
    entry, and not after every install."""
    share = Share(tmp_path)
    ours, theirs = share.workspace("ours"), share.workspace("theirs")
    node(theirs, "A", "a", goal(theirs, "G"))
    ours.paths.project_guidance_path.unlink()

    share.pull(ours, share.push(theirs))

    assert _file(ours) is None


class _Stopped(BaseException):
    """The process stopping: nothing after it in the call runs."""


def test_a_stop_in_the_rendering_is_finished_by_the_next_recovery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    share = Share(tmp_path)
    ours, theirs = share.workspace("ours"), share.workspace("theirs")
    theirs.update_project_guidance([_entry("one", "Rendered at recovery.")], actor="human")
    checkpoint = share.push(theirs)

    def stop(self: OpenPhysicsStore) -> Path:
        raise _Stopped()

    with monkeypatch.context() as patched:
        patched.setattr(OpenPhysicsStore, "render_project_guidance", stop)
        with pytest.raises(_Stopped):
            share.pull(ours, checkpoint)
    marker = ours.get_sharing_install_state()
    assert marker is not None and marker["phase"] == "finishing"
    logged = _logged(monkeypatch, ours)

    recover_install(ours, ours.paths)

    assert ours.get_sharing_install_state() is None
    assert _file(ours) == _rendered(ours)
    assert b"Rendered at recovery." in _file(ours)
    assert list(staging_root(ours.paths).iterdir()) == []
    assert logged == []


def test_a_rendering_that_fails_is_logged_and_the_install_answers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    share = Share(tmp_path)
    ours, theirs = share.workspace("ours"), share.workspace("theirs")
    theirs.update_project_guidance([_entry("one", "Not rendered.")], actor="human")
    checkpoint = share.push(theirs)
    generated = ours.paths.project_guidance_path.parent
    for entry in generated.iterdir():
        entry.unlink()
    generated.rmdir()
    generated.write_text("a file where the directory stands", encoding="utf-8")
    logged = _logged(monkeypatch, ours)

    share.pull(ours, checkpoint)

    assert ours.get_sharing_install_state() is None
    assert [entry["id"] for entry in ours.get_project_guidance()["entries"]] == ["one"]
    assert logged == [("sharing", "guidance_render_failed")]


def test_an_install_whose_replay_refused_a_placement_still_renders(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    share = Share(tmp_path)
    ours, theirs = share.workspace("ours"), share.workspace("theirs")
    theirs.update_project_guidance([_entry("one", "Rendered beside a refusal.")], actor="human")
    write(theirs, "write-up/refused.tex", "refused\n")
    checkpoint = share.push(theirs)
    real_replace = os.replace

    def refuse(source: Any, destination: Any, *args: Any, **kwargs: Any) -> None:
        if Path(destination).name == "refused.tex":
            raise PermissionError(errno.EACCES, "Permission denied", str(destination))
        real_replace(source, destination, *args, **kwargs)

    monkeypatch.setattr(os, "replace", refuse)

    with pytest.raises(InstallIncompleteError, match="refused.tex"):
        share.pull(ours, checkpoint)

    assert ours.get_sharing_install_state() is None
    assert _file(ours) == _rendered(ours)
    assert b"Rendered beside a refusal." in _file(ours)


@pytest.mark.parametrize("damage", ["intact", "permission", "missing", "rows", "deletions"])
def test_finishing_reads_the_commit_once_and_renders_guidance(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, damage: str,
) -> None:
    import json
    from openphysics.sharing import install
    from sharing_lab import paper

    share = Share(tmp_path)
    ours, theirs = share.workspace("ours"), share.workspace("theirs")
    theirs.update_project_guidance([_entry("one", "Installed.")], actor="human")
    paper(theirs, {"arxiv_id": "2502.00002"}, bibtex="@article{T:2025,title={t}}")
    checkpoint = share.push(theirs)
    logged = _logged(monkeypatch, ours)
    reads: list[Path] = []
    read_text = Path.read_text
    replay_journal = install._replay_journal
    finishing = False

    def replay(*args, **kwargs):
        nonlocal finishing
        answer = replay_journal(*args, **kwargs)
        finishing = True
        return answer

    def read(path, *args, **kwargs):
        if finishing and path.name == install.COMMIT_NAME:
            reads.append(path)
            if damage == "permission":
                raise PermissionError("unreadable commit")
            if damage == "missing":
                raise FileNotFoundError(path)
            if damage in ("rows", "deletions"):
                decoded = json.loads(read_text(path, *args, **kwargs))
                decoded["rows"] = {}
                decoded[damage] = "not a mapping"
                return json.dumps(decoded)
        return read_text(path, *args, **kwargs)

    monkeypatch.setattr(install, "_replay_journal", replay)
    monkeypatch.setattr(Path, "read_text", read)
    share.pull(ours, checkpoint)

    assert len(reads) == 1
    assert _file(ours) == _rendered(ours)
    assert b"Installed." in _file(ours)
    assert ours.get_sharing_install_state() is None
    assert logged == []
    bibliography = ours.paths.literature_dir / "references.bib"
    assert "@article{T:2025" in bibliography.read_text(encoding="utf-8")
    (citation,) = ours.paths.literature_dir.glob("*/cite.bib")
    assert "@article{T:2025" in citation.read_text(encoding="utf-8")
