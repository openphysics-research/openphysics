"""Where an install lands what it brings (sharing.md §"Installing Pull and Move
Base", §"Destination filesystem constraints", §"File anchors").

The literature projection the installed rows derive is rebuilt once the marker
clears; a directory root with no member file is created; a family base that is a
symbolic link to a directory is followed; and a `working_dir` anchor whose
Goal has no stamped directory here is checked at staging against the directory
the replay creates for it, its own.

Every scenario runs through real workspaces sharing one origin folder, as
`test_install.py`'s do.
"""

from __future__ import annotations

import errno
import json
from pathlib import Path

import pytest

from openphysics.capabilities.literature.catalog import LiteratureCatalog
from openphysics.sharing import install as install_module
from openphysics.sharing import operations
from openphysics.sharing import origin as origin_module
from openphysics.sharing.install import (
    commit_install,
    finish_install,
    recover_install,
    stage_install,
    staging_directory,
    staging_root,
)

from install_lab import Share
from sharing_lab import goal, node, paper, record_directory, write


# --- the literature projection (sweep library-010) -------------------------------


def _bibliography(store) -> str | None:
    path = store.paths.literature_dir / "references.bib"
    return path.read_text(encoding="utf-8") if path.exists() else None


def _cite(store, identifiers: dict[str, str]) -> str | None:
    folder = store.find_paper(identifiers)["folder"]
    path = store.paths.literature_dir / folder / "cite.bib"
    return path.read_text(encoding="utf-8") if path.exists() else None


def test_a_pulled_paper_lands_in_the_bibliography(tmp_path: Path) -> None:
    """A Pull that registers a paper writes its `cite.bib` and rebuilds
    `references.bib` over every paper the workspace holds."""
    share = Share(tmp_path)
    ours = share.workspace("ours")
    paper(ours, {"arxiv_id": "2401.11111"}, bibtex="@article{Ours:2024,title={ours}}")
    LiteratureCatalog(ours, ours.paths).regenerate_references_bib()
    theirs = share.workspace("theirs")
    paper(theirs, {"arxiv_id": "2502.00002"}, bibtex="@article{Theirs:2025,title={theirs}}")

    share.pull(ours, share.push(theirs))

    assert _cite(ours, {"arxiv_id": "2502.00002"}) == "@article{Theirs:2025,title={theirs}}"
    bibliography = _bibliography(ours)
    assert bibliography is not None
    assert "@article{Ours:2024" in bibliography and "@article{Theirs:2025" in bibliography
    assert ours.get_sharing_install_state() is None


def test_a_paper_a_move_base_removes_leaves_the_bibliography(tmp_path: Path) -> None:
    """A Move Base onto a checkpoint without a paper the workspace held deletes
    it, and `references.bib` no longer cites it."""
    share = Share(tmp_path)
    ours = share.workspace("ours")
    paper(ours, {"arxiv_id": "2401.11111"}, bibtex="@article{Gone:2024,title={gone}}")
    LiteratureCatalog(ours, ours.paths).regenerate_references_bib()
    base = share.push(ours)
    theirs = share.workspace("theirs")
    share.move_base(theirs, base)
    theirs.delete_shared_literature_entries([{"arxiv_id": "2401.11111"}])
    LiteratureCatalog(theirs, theirs.paths).regenerate_references_bib()
    without = share.push(theirs)
    assert "@article{Gone:2024" in (_bibliography(ours) or "")

    preview = share.preview_move_base(ours, without)
    removals = {choice_id: "deleted" for choice_id in preview.plan.unresolved}
    assert operations.apply_preview(ours, ours.paths, preview, removals) is None

    assert ours.find_paper({"arxiv_id": "2401.11111"}) is None
    assert "@article{Gone:2024" not in (_bibliography(ours) or "")


def test_a_recovered_install_rebuilds_the_bibliography(tmp_path: Path) -> None:
    """An install whose process stopped after its commit is finished at the next
    start, and the rebuild follows the marker clearing there too."""
    share = Share(tmp_path)
    theirs = share.workspace("theirs")
    paper(theirs, {"arxiv_id": "2502.00002"}, bibtex="@article{Theirs:2025,title={theirs}}")
    ours = share.workspace("ours")
    preview = share.preview_pull(ours, share.push(theirs))
    origin, plan = operations._install_plan(
        ours, ours.paths, preview, preview.plan, preview.draft,
        operation="pull", materialization=preview.materializations[preview.checkpoint_id],
    )
    install_id = stage_install(ours, ours.paths, origin, plan)
    commit_install(ours, ours.paths, install_id)
    assert _bibliography(ours) is None

    recover_install(ours, ours.paths)

    assert ours.get_sharing_install_state() is None
    assert "@article{Theirs:2025" in (_bibliography(ours) or "")
    assert _cite(ours, {"arxiv_id": "2502.00002"}) == "@article{Theirs:2025,title={theirs}}"


class _Stopped(BaseException):
    """The process stopping: nothing after it in the call runs."""


def test_a_rebuild_a_stop_interrupted_runs_at_the_next_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The process stops after the marker clears and before the rebuild: the
    install's staging, which no marker names, still holds the commit naming the
    paper it wrote, and the next start rebuilds the projection before sweeping
    it. A staging that never committed is swept with nothing logged."""
    share = Share(tmp_path)
    theirs = share.workspace("theirs")
    paper(theirs, {"arxiv_id": "2502.00002"}, bibtex="@article{T:2025,title={t}}")
    ours = share.workspace("ours")
    checkpoint = share.push(theirs)

    def stop(*args, **kwargs) -> None:
        raise _Stopped()

    with monkeypatch.context() as patched:
        patched.setattr(install_module, "_rebuild_literature", stop)
        with pytest.raises(_Stopped):
            share.pull(ours, checkpoint)
    assert ours.get_sharing_install_state() is None
    left = [entry.name for entry in staging_root(ours.paths).iterdir()]
    assert len(left) == 1 and _bibliography(ours) is None
    (staging_root(ours.paths) / "install-0123456789abcdef").mkdir()
    logged: list[str] = []
    real = ours.logger.warning

    def record(component: str, event: str, message: str, **kwargs):
        logged.append(event)
        return real(component, event, message, **kwargs)

    monkeypatch.setattr(ours.logger, "warning", record)

    recover_install(ours, ours.paths)

    assert "@article{T:2025" in (_bibliography(ours) or "")
    assert _cite(ours, {"arxiv_id": "2502.00002"}) == "@article{T:2025,title={t}}"
    assert list(staging_root(ours.paths).iterdir()) == []
    assert logged == []


def test_a_failed_rebuild_leaves_the_install_finished(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The projection is rebuilt after the install and reported apart from it: a
    rebuild that fails is logged, and the Pull stands installed."""
    share = Share(tmp_path)
    theirs = share.workspace("theirs")
    paper(theirs, {"arxiv_id": "2502.00002"}, bibtex="@article{Theirs:2025,title={theirs}}")
    ours = share.workspace("ours")
    checkpoint = share.push(theirs)

    def refuse(catalog: LiteratureCatalog) -> None:
        raise PermissionError(13, "Permission denied", str(catalog.literature_dir))

    monkeypatch.setattr(LiteratureCatalog, "rebuild_bibliography", refuse)
    logged: list[tuple[str, str, dict]] = []
    real = ours.logger.warning

    def record(component: str, event: str, message: str, **kwargs):
        logged.append((component, event, kwargs.get("context") or {}))
        return real(component, event, message, **kwargs)

    monkeypatch.setattr(ours.logger, "warning", record)

    share.pull(ours, checkpoint)

    assert ours.find_paper({"arxiv_id": "2502.00002"}) is not None
    assert ours.get_sharing_install_state() is None
    assert [(component, event) for component, event, _ in logged] == [
        ("sharing", "literature_rebuild_failed")
    ]
    assert "Permission denied" in logged[0][2]["error"]


def test_an_install_that_writes_no_paper_leaves_the_projection_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only an install that wrote or deleted a paper rebuilds the projection."""
    share = Share(tmp_path)
    theirs = share.workspace("theirs")
    node(theirs, "A", "a", goal(theirs, "G"))
    ours = share.workspace("ours")
    rebuilt: list[int] = []
    monkeypatch.setattr(
        LiteratureCatalog, "rebuild_bibliography", lambda catalog: rebuilt.append(1)
    )

    share.pull(ours, share.push(theirs))

    assert rebuilt == []


# --- a directory root with no member file (sweep library-005) ---------------------


def _empty_imports(store) -> None:
    """An import root that is an empty directory, and one holding only build output."""
    (store.paths.root / "openphysics-imports/empty").mkdir(parents=True)
    cache = store.paths.root / "openphysics-imports/only-cache/__pycache__"
    cache.mkdir(parents=True)
    (cache / "x.pyc").write_bytes(b"x")
    store.set_onboarded_files(
        [
            {"path": "openphysics-imports/empty", "build_policy": "buildable"},
            {"path": "openphysics-imports/only-cache", "build_policy": "buildable"},
        ]
    )


def test_an_import_root_with_no_member_file_is_created(tmp_path: Path) -> None:
    """A root a Pull brings is written whole, an empty one too: the receiver's next
    Push carries it as it arrived, and its author is offered no removal."""
    share = Share(tmp_path, audience="personal")
    theirs = share.workspace("theirs")
    _empty_imports(theirs)
    ours = share.workspace("ours")

    share.pull(ours, share.push(theirs))

    for root in ("openphysics-imports/empty", "openphysics-imports/only-cache"):
        assert (ours.paths.root / root).is_dir()
        assert list((ours.paths.root / root).iterdir()) == []
    back = share.preview_pull(theirs, share.push(ours))
    assert back.plan.unresolved == ()
    assert back.plan.deletions == ()


def test_a_cited_record_directory_with_no_file_is_created(tmp_path: Path) -> None:
    share = Share(tmp_path, audience="personal")
    theirs = share.workspace("theirs")
    reference = record_directory(theirs, "abc.1_R1", {})
    (theirs.paths.root / reference).mkdir(parents=True)
    ours = share.workspace("ours")

    share.pull(ours, share.push(theirs))

    assert (ours.paths.root / reference).is_dir()
    back = share.preview_pull(theirs, share.push(ours))
    assert back.plan.unresolved == ()


def test_an_empty_record_directory_named_as_a_local_open_round_is_renamed(
    tmp_path: Path,
) -> None:
    """An incoming record directory with no file meets a local open round of its
    name as one with files does: it lands beside it under the rename (ruling R26)."""
    share = Share(tmp_path)
    theirs = share.workspace("theirs")
    reference = record_directory(theirs, "calc.1_R1", {})
    (theirs.paths.root / reference).mkdir(parents=True)
    checkpoint = share.push(theirs)
    ours = share.workspace("ours")
    write(ours, f"{reference}/run.py", "print('ours, still running')")

    share.pull(ours, checkpoint)

    assert (ours.paths.root / reference / "run.py").read_text() == "print('ours, still running')"
    renamed = ours.paths.root / f"{reference}_{checkpoint[:8]}"
    assert renamed.is_dir() and list(renamed.iterdir()) == []


def test_an_empty_root_is_created_by_a_replay_after_a_crash(tmp_path: Path) -> None:
    """The root's creation is a journal step of its own, replayed at recovery."""
    share = Share(tmp_path, audience="personal")
    theirs = share.workspace("theirs")
    _empty_imports(theirs)
    ours = share.workspace("ours")
    preview = share.preview_pull(ours, share.push(theirs))
    origin, plan = operations._install_plan(
        ours, ours.paths, preview, preview.plan, preview.draft,
        operation="pull", materialization=preview.materializations[preview.checkpoint_id],
    )
    install_id = stage_install(ours, ours.paths, origin, plan)
    steps, _ = install_module._read_journal(
        staging_directory(ours.paths, install_id) / install_module.JOURNAL_NAME
    )
    assert [step["path"] for step in steps if step["op"] == "directory"] == [
        "openphysics-imports/empty",
        "openphysics-imports/only-cache",
    ]
    commit_install(ours, ours.paths, install_id)
    assert not (ours.paths.root / "openphysics-imports/empty").exists()

    recover_install(ours, ours.paths)

    assert (ours.paths.root / "openphysics-imports/empty").is_dir()
    assert (ours.paths.root / "openphysics-imports/only-cache").is_dir()


def test_a_local_file_where_an_empty_root_lands_refuses_at_staging(tmp_path: Path) -> None:
    share = Share(tmp_path, audience="personal")
    theirs = share.workspace("theirs")
    _empty_imports(theirs)
    ours = share.workspace("ours")
    write(ours, "openphysics-imports", "a local file")
    preview = share.preview_pull(ours, share.push(theirs))

    refreshed = operations.apply_preview(ours, ours.paths, preview)

    assert refreshed is not None
    assert "openphysics-imports/empty: a local file stands at openphysics-imports" in (
        refreshed.notice or ""
    )
    assert ours.get_sharing_install_state() is None


# --- a family base that is a symbolic link (sweep library-004) ---------------------


def _linked(store, base: str, target: Path) -> Path:
    """Replace the project's ``base`` with a symbolic link to ``target``."""
    target.mkdir(parents=True, exist_ok=True)
    link = store.paths.root / base
    if link.is_dir() and not link.is_symlink():
        link.rmdir()
    link.parent.mkdir(parents=True, exist_ok=True)
    link.symlink_to(target, target_is_directory=True)
    return target


def test_a_write_up_base_linked_to_a_directory_is_followed(tmp_path: Path) -> None:
    """The install writes through a linked `write-up/`, as capture reads through it."""
    share = Share(tmp_path)
    theirs = share.workspace("theirs")
    write(theirs, "write-up/intro.tex", "hello\n")
    ours = share.workspace("ours")
    real = _linked(ours, "write-up", tmp_path / "elsewhere" / "write-up")

    share.pull(ours, share.push(theirs))

    assert (ours.paths.root / "write-up").is_symlink()
    assert (real / "intro.tex").read_text() == "hello\n"


def test_a_calculations_base_linked_to_a_directory_is_followed(tmp_path: Path) -> None:
    """A Goal's working directory is created and stamped behind a linked
    `calculations/`."""
    share = Share(tmp_path)
    theirs = share.workspace("theirs")
    g = goal(theirs, "Horizon")
    workdir = theirs.paths.root / "calculations" / "Horizon.0"
    workdir.mkdir(parents=True)
    (workdir / ".openphysics-target").write_text(f'{{"target_id": "{g}", "revision": 0}}')
    (workdir / "run.py").write_text("print(1)")
    ours = share.workspace("ours")
    real = _linked(ours, "calculations", tmp_path / "elsewhere" / "calculations")

    share.pull(ours, share.push(theirs))

    assert (real / "Horizon.0" / "run.py").read_text() == "print(1)"


def test_an_imports_base_linked_to_a_directory_takes_its_roots(tmp_path: Path) -> None:
    share = Share(tmp_path, audience="personal")
    theirs = share.workspace("theirs")
    _empty_imports(theirs)
    write(theirs, "openphysics-imports/notes/a.md", "a")
    rows = theirs.get_onboarded_files()
    theirs.set_onboarded_files(
        [*rows, {"path": "openphysics-imports/notes", "build_policy": "buildable"}]
    )
    ours = share.workspace("ours")
    real = _linked(ours, "openphysics-imports", tmp_path / "elsewhere" / "imports")

    share.pull(ours, share.push(theirs))

    assert (real / "notes" / "a.md").read_text() == "a"
    assert (real / "empty").is_dir() and (real / "only-cache").is_dir()


def test_a_link_below_a_base_still_stands_as_a_local_file(tmp_path: Path) -> None:
    """Only a base, or a directory on its way, is followed: a link below one is
    never written through."""
    share = Share(tmp_path)
    theirs = share.workspace("theirs")
    write(theirs, "write-up/sub/intro.tex", "hello\n")
    ours = share.workspace("ours")
    (ours.paths.root / "write-up").mkdir(exist_ok=True)
    _linked(ours, "write-up/sub", tmp_path / "elsewhere" / "sub")
    preview = share.preview_pull(ours, share.push(theirs))

    refreshed = operations.apply_preview(ours, ours.paths, preview)

    assert refreshed is not None
    assert "write-up/sub/intro.tex: a local file stands at write-up/sub" in (refreshed.notice or "")
    assert not (tmp_path / "elsewhere" / "sub" / "intro.tex").exists()


def test_a_base_linked_to_a_file_stands_as_a_local_file(tmp_path: Path) -> None:
    share = Share(tmp_path)
    theirs = share.workspace("theirs")
    write(theirs, "write-up/intro.tex", "hello\n")
    ours = share.workspace("ours")
    elsewhere = tmp_path / "elsewhere.txt"
    elsewhere.write_text("a file")
    link = ours.paths.root / "write-up"
    if link.is_dir():
        link.rmdir()
    link.symlink_to(elsewhere)
    preview = share.preview_pull(ours, share.push(theirs))

    refreshed = operations.apply_preview(ours, ours.paths, preview)

    assert refreshed is not None
    assert "write-up/intro.tex: a local file stands at write-up" in (refreshed.notice or "")


# --- a Goal with no stamped working directory here (sweep library-003) -------------


def _working_directory(
    store, name: str, target_id: str, revision: int, files: dict[str, str]
) -> Path:
    directory = store.paths.root / "calculations" / name
    directory.mkdir(parents=True, exist_ok=True)
    (directory / ".openphysics-target").write_text(
        json.dumps({"target_id": target_id, "revision": revision})
    )
    for relative, body in files.items():
        (directory / relative).parent.mkdir(parents=True, exist_ok=True)
        (directory / relative).write_text(body)
    return directory


def _stamped(store) -> dict[str, tuple[str, dict[str, str]]]:
    """Each working directory under `calculations/`: its Goal and its files."""
    found: dict[str, tuple[str, dict[str, str]]] = {}
    for directory in sorted((store.paths.root / "calculations").iterdir()):
        stamp = json.loads((directory / ".openphysics-target").read_text())
        files = {
            path.relative_to(directory).as_posix(): path.read_text()
            for path in sorted(directory.rglob("*"))
            if path.is_file() and path.name != ".openphysics-target"
        }
        found[directory.name] = (stamp["target_id"], files)
    return found


def test_two_goals_whose_labels_slug_alike_keep_their_files_apart(tmp_path: Path) -> None:
    """`spin chain` and `spin-chain` name one conventional directory; checked at
    staging against the directories the replay creates, each Goal's file lands
    in its own."""
    share = Share(tmp_path)
    theirs = share.workspace("theirs")
    g1 = goal(theirs, "spin chain")
    g2 = goal(theirs, "spin-chain")
    ours = share.workspace("ours")
    share.pull(ours, share.push(theirs))
    _working_directory(theirs, "spin-chain.0", g1, 0, {"x.py": "one"})
    _working_directory(theirs, "spin-chain.0-2", g2, 0, {"x.py": "two"})

    share.pull(ours, share.push(theirs))

    held = {target: files for target, files in _stamped(ours).values()}
    assert held == {g1: {"x.py": "one"}, g2: {"x.py": "two"}}


def test_two_goals_whose_labels_slug_alike_are_planned_into_two_directories(
    tmp_path: Path,
) -> None:
    """Of two Goals whose labels slug alike, one brings a file `res` and the
    other a file `res/y`: staging plans `<slug>.0` for one and `<slug>.0-2` for
    the other, so neither file stands below the other, and each Goal's files
    land in the directory planned for it."""
    share = Share(tmp_path)
    theirs = share.workspace("theirs")
    g1 = goal(theirs, "spin chain")
    g2 = goal(theirs, "spin-chain")
    ours = share.workspace("ours")
    share.pull(ours, share.push(theirs))
    _working_directory(theirs, "a", g1, 0, {"res": "one"})
    _working_directory(theirs, "b", g2, 0, {"res/y": "two"})
    preview = share.preview_pull(ours, share.push(theirs))
    origin, plan = operations._install_plan(
        ours, ours.paths, preview, preview.plan, preview.draft,
        operation="pull", materialization=preview.materializations[preview.checkpoint_id],
    )
    planned = {
        target: name
        for (target, _, _), name in install_module._planned_working_directories(
            ours, ours.paths, plan, insensitive=False
        ).items()
    }
    assert sorted(planned.values()) == ["spin-chain.0", "spin-chain.0-2"]

    install_module.install(ours, ours.paths, origin, plan)

    assert _stamped(ours) == {
        planned[g1]: (g1, {"res": "one"}),
        planned[g2]: (g2, {"res/y": "two"}),
    }
    assert ours.get_sharing_install_state() is None


def test_a_directory_another_goal_left_is_no_obstacle(tmp_path: Path) -> None:
    """The conventional name of a held Goal is taken by a directory another Goal
    left, holding `out/`: the Goal's incoming file `out` lands in the directory
    the replay creates beside it, rather than being refused against that one."""
    share = Share(tmp_path)
    theirs = share.workspace("theirs")
    g = goal(theirs, "Horizon")
    node(theirs, "A", "a", g)
    ours = share.workspace("ours")
    share.pull(ours, share.push(theirs))
    other = "target-0000000000000000"
    _working_directory(ours, "Horizon.0", other, 0, {"out/old.txt": "another Goal's output"})
    _working_directory(theirs, "horizon.0", g, 0, {"out": "their result"})

    share.pull(ours, share.push(theirs))

    landed = _stamped(ours)
    assert landed["Horizon.0"] == (other, {"out/old.txt": "another Goal's output"})
    assert landed["Horizon.0-2"] == (g, {"out": "their result"})


def test_a_replay_after_a_crash_lands_each_goals_files_in_its_own_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The replay stops at its second file move, after the first Goal's directory
    is made; recovery replays from the first unmarked step, and each Goal's files
    land in its own directory."""
    share = Share(tmp_path)
    theirs = share.workspace("theirs")
    g1 = goal(theirs, "spin chain")
    g2 = goal(theirs, "spin-chain")
    ours = share.workspace("ours")
    share.pull(ours, share.push(theirs))
    _working_directory(theirs, "a", g1, 0, {"x.py": "one", "y.py": "one"})
    _working_directory(theirs, "b", g2, 0, {"x.py": "two"})
    preview = share.preview_pull(ours, share.push(theirs))
    origin, plan = operations._install_plan(
        ours, ours.paths, preview, preview.plan, preview.draft,
        operation="pull", materialization=preview.materializations[preview.checkpoint_id],
    )
    fsynced: list[Path] = []
    real_fsync = origin_module._fsync_directory
    with monkeypatch.context() as patched:
        patched.setattr(
            origin_module, "_fsync_directory",
            lambda directory: (fsynced.append(Path(directory)), real_fsync(directory)),
        )
        install_id = stage_install(ours, ours.paths, origin, plan)
    staging = staging_directory(ours.paths, install_id)
    staged = staging / install_module.FILES_DIRNAME
    assert sorted(path.name for path in staged.iterdir()) == ["0", "1", "2"]
    assert all(path.is_file() for path in staged.iterdir())
    assert fsynced.count(staged) == 1
    commit_install(ours, ours.paths, install_id)
    replace = install_module.os.replace
    moves: list[str] = []

    def stops_at_the_second_move(source, destination, *args, **kwargs):
        if Path(source).is_relative_to(staging / install_module.FILES_DIRNAME):
            moves.append(str(destination))
            if len(moves) == 2:
                raise OSError(errno.EIO, "Input/output error", str(destination))
        return replace(source, destination, *args, **kwargs)

    with monkeypatch.context() as patched:
        patched.setattr(install_module.os, "replace", stops_at_the_second_move)
        with pytest.raises(OSError, match="Input/output error"):
            finish_install(ours, ours.paths, install_id)
    assert ours.get_sharing_install_state()["phase"] == "finishing"
    assert len(moves) == 2

    recover_install(ours, ours.paths)

    held = {target: files for target, files in _stamped(ours).values()}
    assert held == {g1: {"x.py": "one", "y.py": "one"}, g2: {"x.py": "two"}}
