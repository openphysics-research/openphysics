"""LaTeX over a path the process cannot inspect.

A path that cannot be inspected is left alone. An occupied prelude name and
a compile log that cannot be read both have diagnostics.
"""

from __future__ import annotations

import errno
import hashlib
import json
import os
import signal
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from openphysics.capabilities.latex import LatexCapability, LatexConfig
from openphysics.capabilities.latex import version as latex_module
from openphysics.errors import NotFoundError, OpenPhysicsError, ValidationError
from openphysics.project import ProjectPaths
from tests.unit.render.hostile_files import failing_stat, locked, loop, needs_enforced_modes

_PLAIN_HARVMAC = "\\input harvmac\n$$ a = b \\eqno(1) $$\n\\bye\n"
_PRELUDE = f"openphysics-plain-prelude-{hashlib.sha256(b'paper.pdf').hexdigest()}.tex"


def _real(path: Path) -> Path:
    return Path(os.path.realpath(path))


def _engine(monkeypatch: pytest.MonkeyPatch, write) -> list[list[str]]:
    """The engine lookups answer, and the run is ``write`` in the workdir."""
    monkeypatch.setattr(latex_module, "find_executable", lambda name, **k: f"/usr/bin/{name}")
    monkeypatch.setattr(
        latex_module.LatexCapability, "resolve_plain_tex_engine", lambda self: "/usr/bin/pdftex"
    )
    calls: list[list[str]] = []

    def run(cmd, **kwargs):
        calls.append(list(cmd))
        status = write(cmd, Path(kwargs["cwd"])) or 0
        return subprocess.CompletedProcess(cmd, status, b"", b"")

    monkeypatch.setattr(latex_module.subprocess, "run", run)
    return calls


def test_compile_leaves_a_file_under_the_preludes_name_it_could_not_inspect(
    monkeypatch: pytest.MonkeyPatch, project_paths: ProjectPaths
) -> None:
    root = project_paths.root
    (root / "paper.tex").write_text(_PLAIN_HARVMAC)
    prelude = root / _PRELUDE
    prelude.write_text("% someone else's\n")

    def write(cmd, workdir):
        (workdir / "paper.log").write_text("Output written on paper.pdf (1 page).")
        (workdir / "paper.pdf").write_bytes(b"%PDF-1.5")

    calls = _engine(monkeypatch, write)
    failing_stat(monkeypatch, _real(prelude))

    result = LatexCapability(project_paths, LatexConfig(enabled=True)).compile("paper.tex")

    monkeypatch.undo()
    assert result["ok"] is True
    assert result["notes"] == [
        f"OpenPhysics skipped the plain-TeX prelude because {_PRELUDE!r} could not be accessed "
        "(Input/output error)."
    ]
    assert calls[0][-1] == "paper.tex"
    assert not any("-jobname" in token for token in calls[0])
    assert prelude.read_text() == "% someone else's\n"


def test_compile_writes_and_removes_the_prelude_where_nothing_is_there(
    monkeypatch: pytest.MonkeyPatch, project_paths: ProjectPaths
) -> None:
    root = project_paths.root
    (root / "paper.tex").write_text(_PLAIN_HARVMAC)
    seen: list[bool] = []

    def write(cmd, workdir):
        seen.append((workdir / _PRELUDE).is_file())
        (workdir / "paper.log").write_text("Output written on paper.pdf (1 page).")
        (workdir / "paper.pdf").write_bytes(b"%PDF-1.5")

    calls = _engine(monkeypatch, write)

    result = LatexCapability(project_paths, LatexConfig(enabled=True)).compile("paper.tex")

    assert result["ok"] is True
    assert seen == [True]
    assert "-jobname=paper" in calls[0]
    assert not (root / _PRELUDE).exists()


def test_plain_tex_papers_in_the_same_directory_each_get_a_prelude(
    monkeypatch: pytest.MonkeyPatch, project_paths: ProjectPaths,
) -> None:
    root = project_paths.root
    for stem in ("a", "b"):
        (root / f"{stem}.tex").write_text(_PLAIN_HARVMAC)
    engines = threading.Barrier(2)
    seen = []

    def write(cmd, workdir):
        engines.wait(timeout=5)
        seen.append((cmd[-1], sorted(workdir.glob("openphysics-plain-prelude-*.tex"))))
        engines.wait(timeout=5)
        return 1

    _engine(monkeypatch, write)
    capability = LatexCapability(project_paths, LatexConfig(enabled=True))
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(capability.compile, ("a.tex", "b.tex")))

    assert all(not result["ok"] for result in results)
    assert len({invocation for invocation, _ in seen}) == 2
    for invocation, preludes in seen:
        assert len(preludes) == 2
        assert any(rf"\input{{{prelude.stem}}}" in invocation for prelude in preludes)
    assert not list(root.glob("openphysics-plain-prelude-*.tex"))


def test_compile_over_a_log_it_cannot_inspect_fails_and_keeps_the_log(
    monkeypatch: pytest.MonkeyPatch, project_paths: ProjectPaths
) -> None:
    root = project_paths.root
    (root / "draft.tex").write_text("\\documentclass{article}\\begin{document}x\\end{document}")
    (root / "draft.pdf").write_bytes(b"%PDF-earlier")

    (root / "draft.log").write_text("! Undefined control sequence.\nl.5 \\foo\n")
    (root / "draft.aux").write_text("\\relax\n")
    calls = _engine(monkeypatch, lambda *_: pytest.fail("uninspectable log launched the engine"))
    failing_stat(monkeypatch, _real(root / "draft.log"))

    result = LatexCapability(project_paths, LatexConfig(enabled=True)).compile("draft.tex")

    monkeypatch.undo()
    assert not result["ok"]
    assert calls == []
    assert result["notes"] == [
        "The compile log at 'draft.log' could not be accessed (Input/output error)."
    ]
    assert (root / "draft.log").read_text().startswith("! Undefined control sequence.")
    assert (root / "draft.aux").is_file()
    assert (root / "draft.pdf").is_file()


def test_compile_with_no_log_does_not_pass_on_the_earlier_pdf(
    monkeypatch: pytest.MonkeyPatch, project_paths: ProjectPaths
) -> None:
    root = project_paths.root
    (root / "draft.tex").write_text("\\documentclass{article}\\begin{document}x\\end{document}")
    earlier = root / "draft.pdf"
    earlier.write_bytes(b"%PDF-earlier")

    def write(cmd, workdir):
        (workdir / "draft.aux").write_text("\\relax")

    _engine(monkeypatch, write)

    result = LatexCapability(project_paths, LatexConfig(enabled=True)).compile("draft.tex")

    assert result["ok"] is False
    assert result["notes"] == ["The LaTeX run left no log at 'draft.log'."]
    assert earlier.read_bytes() == b"%PDF-earlier"
    assert (root / "draft.aux").is_file()


@pytest.mark.parametrize("failure", ["stale", "nonzero", "no-output-record"])
def test_compile_requires_the_last_pass_to_report_success(
    monkeypatch: pytest.MonkeyPatch, project_paths: ProjectPaths, failure: str,
) -> None:
    root = project_paths.root
    (root / "paper.tex").write_text("\\documentclass{article}")
    pdf, log, aux = (root / f"paper.{suffix}" for suffix in ("pdf", "log", "aux"))
    pdf.write_bytes(b"earlier")
    log.write_text("Output written on paper.pdf (1 page).")
    aux.write_text("earlier aux")

    def write(cmd, workdir):
        if failure == "stale":
            return 1
        pdf.write_bytes(b"new")
        if failure == "nonzero":
            log.write_text("Output written on paper.pdf (1 page).")
            return 1
        log.write_text("No pages of output.")
        return 0

    calls = _engine(monkeypatch, write)
    result = LatexCapability(project_paths, LatexConfig(enabled=True)).compile("paper.tex")

    assert not result["ok"] and len(calls) == 1
    assert pdf.read_bytes() == b"earlier"
    assert aux.is_file()
    assert log.exists() is (failure != "stale")


@pytest.mark.skipif(os.name != "posix", reason="uses SIGKILL")
def test_a_killed_compiles_pdf_copy_survives_until_that_paper_compiles(
    monkeypatch: pytest.MonkeyPatch, project_paths: ProjectPaths,
) -> None:
    root = project_paths.root
    paper = root / "paper"
    paper.mkdir()
    (paper / "main.tex").write_text("\\documentclass{article}")
    (paper / "main.pdf").write_bytes(b"earlier")
    killed = subprocess.run(
        [sys.executable, "-c", """
import os
import signal
import sys
from pathlib import Path

from openphysics.capabilities.latex import LatexCapability, LatexConfig
from openphysics.capabilities.latex import version
from openphysics.project import ProjectPaths

version.find_executable = lambda name, **kwargs: "/usr/bin/" + name
def stop(*args, **kwargs):
    (Path(kwargs["cwd"]) / "main.pdf").write_bytes(b"interrupted output")
    os.kill(os.getpid(), signal.SIGKILL)
version.subprocess.run = stop
LatexCapability(ProjectPaths(Path(sys.argv[1])), LatexConfig(enabled=True)).compile("paper/main.tex")
""", str(root)],
        capture_output=True,
        timeout=30,
    )
    assert killed.returncode == -signal.SIGKILL, killed.stderr.decode()
    private_copies = [
        path for path in project_paths.openphysics_dir.rglob("*.pdf")
        if path.read_bytes() == b"earlier"
    ]
    copies_in_paper = list(paper.rglob("*.pdf"))

    (root / "second.tex").write_text("\\documentclass{article}")

    def write(_cmd, workdir):
        (workdir / "second.pdf").write_bytes(b"new")
        (workdir / "second.log").write_text("Output written on second.pdf (1 page).")

    _engine(monkeypatch, write)
    assert LatexCapability(project_paths, LatexConfig(enabled=True)).compile("second.tex")["ok"]

    assert copies_in_paper == [paper / "main.pdf"]
    assert len(private_copies) == 1
    assert private_copies[0].read_bytes() == b"earlier"

    def fail(_cmd, workdir):
        (workdir / "main.pdf").write_bytes(b"failed output")
        (workdir / "main.log").write_text("No pages of output.")
        return 1

    _engine(monkeypatch, fail)
    assert not LatexCapability(project_paths, LatexConfig(enabled=True)).compile("paper/main.tex")["ok"]
    assert (paper / "main.pdf").read_bytes() == b"earlier"
    assert not private_copies[0].exists()

    def succeed(_cmd, workdir):
        (workdir / "main.pdf").write_bytes(b"new")
        (workdir / "main.log").write_text("Output written on main.pdf (1 page).")

    _engine(monkeypatch, succeed)
    assert LatexCapability(project_paths, LatexConfig(enabled=True)).compile("paper/main.tex")["ok"]
    assert not private_copies[0].exists()


@pytest.mark.parametrize("intervening_edit", ["external-build", "deleted-pdf", "new-paper"])
def test_a_completed_failure_does_not_restore_stale_pdf_bytes_on_the_next_failure(
    monkeypatch: pytest.MonkeyPatch, project_paths: ProjectPaths, intervening_edit: str,
) -> None:
    root = project_paths.root
    tex, pdf, log = (root / f"paper.{suffix}" for suffix in ("tex", "pdf", "log"))
    tex.write_text("\\documentclass{article}")
    capability = LatexCapability(project_paths, LatexConfig(enabled=True))

    def first_build(_cmd, _workdir):
        pdf.write_bytes(b"first build")
        log.write_text("Output written on paper.pdf (1 page).")

    def fail_with_output(_cmd, _workdir):
        pdf.write_bytes(b"partial output")
        return 1

    _engine(monkeypatch, first_build)
    assert capability.compile(tex.name)["ok"]
    _engine(monkeypatch, fail_with_output)
    assert not capability.compile(tex.name)["ok"]
    assert pdf.read_bytes() == b"first build"

    if intervening_edit == "external-build":
        pdf.write_bytes(b"external build")
    else:
        pdf.unlink()
        if intervening_edit == "new-paper":
            tex.unlink()
            tex.write_text("\\documentclass{report}")
        _engine(monkeypatch, lambda *_: 1)

    assert not capability.compile(tex.name)["ok"]
    if intervening_edit == "external-build":
        assert pdf.read_bytes() == b"external build"
    else:
        assert not pdf.exists()


@pytest.mark.parametrize("action", ["leave", "rename", "delete-many", "untouched-pdf"])
def test_a_completed_failure_does_not_leave_recovery_copies(
    monkeypatch: pytest.MonkeyPatch, project_paths: ProjectPaths, action: str,
) -> None:
    root = project_paths.root
    capability = LatexCapability(project_paths, LatexConfig(enabled=True))

    def fail(_cmd, workdir):
        if action != "untouched-pdf":
            (workdir / "paper.pdf").write_bytes(b"partial")
        return 1

    _engine(monkeypatch, fail)
    for index in range(8 if action == "delete-many" else 1):
        folder = root / str(index)
        folder.mkdir()
        (folder / "paper.tex").write_text("\\documentclass{article}")
        (folder / "paper.pdf").write_bytes(b"earlier")
        assert not capability.compile(f"{index}/paper.tex")["ok"]
        assert (folder / "paper.pdf").read_bytes() == b"earlier"
        if action == "rename":
            folder.rename(root / "renamed")
            assert not capability.compile("renamed/paper.tex")["ok"]
        if action == "delete-many":
            (folder / "paper.pdf").unlink()
            (folder / "paper.tex").unlink()
            folder.rmdir()

    assert not list(project_paths.latex_compile_dir.rglob("previous.pdf"))


def test_compile_exception_discards_the_copy_after_restoring_the_pdf(
    monkeypatch: pytest.MonkeyPatch, project_paths: ProjectPaths,
) -> None:
    root = project_paths.root
    (root / "paper.tex").write_text("\\documentclass{article}")
    pdf = root / "paper.pdf"
    pdf.write_bytes(b"earlier")

    def fail(_cmd, _workdir):
        pdf.write_bytes(b"partial output")
        raise OSError("engine disappeared")

    _engine(monkeypatch, fail)
    with pytest.raises(OSError, match="engine disappeared"):
        LatexCapability(project_paths, LatexConfig(enabled=True)).compile("paper.tex")

    assert pdf.read_bytes() == b"earlier"
    assert not list(project_paths.latex_compile_dir.rglob("previous.pdf"))


def test_full_disk_removes_a_partial_recovery_copy(
    monkeypatch: pytest.MonkeyPatch, project_paths: ProjectPaths,
) -> None:
    root = project_paths.root
    (root / "paper.tex").write_text("\\documentclass{article}")
    pdf = root / "paper.pdf"
    pdf.write_bytes(b"earlier")
    calls = _engine(monkeypatch, lambda *_: pytest.fail("engine ran without a complete copy"))

    def fill_disk(source, destination):
        destination.write_bytes(source.read_bytes()[:2])
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(latex_module.shutil, "copy2", fill_disk)
    result = LatexCapability(project_paths, LatexConfig(enabled=True)).compile("paper.tex")

    assert not result["ok"] and not calls
    assert "No space left on device" in result["notes"][0]
    assert pdf.read_bytes() == b"earlier"
    assert not list(project_paths.latex_compile_dir.rglob("*.pdf"))


@pytest.mark.parametrize("exit_status", [0, 1])
@pytest.mark.parametrize("held_name", ["previous.pdf", "deadline"])
def test_recovery_cleanup_failure_leaves_the_compile_result_and_names_the_file(
    monkeypatch: pytest.MonkeyPatch, project_paths: ProjectPaths, exit_status: int, held_name: str,
) -> None:
    root = project_paths.root
    (root / "paper.tex").write_text("\\documentclass{article}")
    pdf = root / "paper.pdf"
    pdf.write_bytes(b"earlier")
    held_file = None
    unlink = Path.unlink

    def unlink_unless_held(path, *args, **kwargs):
        if path == held_file:
            raise PermissionError(errno.EACCES, "Permission denied", path)
        return unlink(path, *args, **kwargs)

    def write(_cmd, workdir):
        nonlocal held_file
        held_file, = project_paths.latex_compile_dir.rglob(held_name)
        pdf.write_bytes(b"new")
        (workdir / "paper.log").write_text("Output written on paper.pdf (1 page).")
        return exit_status

    _engine(monkeypatch, write)
    monkeypatch.setattr(Path, "unlink", unlink_unless_held)
    result = LatexCapability(project_paths, LatexConfig(enabled=True)).compile("paper.tex")

    assert result["ok"] is (exit_status == 0)
    assert pdf.read_bytes() == (b"new" if exit_status == 0 else b"earlier")
    assert held_file is not None
    relative = held_file.relative_to(root).as_posix()
    assert f"The LaTeX recovery file {relative!r} could not be removed (Permission denied)." in result["notes"]


@pytest.mark.skipif(os.name == "nt", reason="injects a Unix flock error")
@pytest.mark.parametrize("earlier", [False, True])
@pytest.mark.parametrize("code", [errno.ENOLCK, errno.ETIMEDOUT])
def test_native_lock_errors_follow_the_recovery_directory_policy(
    monkeypatch: pytest.MonkeyPatch, project_paths: ProjectPaths, earlier: bool, code: int,
) -> None:
    import fcntl

    root = project_paths.root
    (root / "paper.tex").write_text("\\documentclass{article}")
    pdf = root / "paper.pdf"
    if earlier:
        pdf.write_bytes(b"earlier")

    def write(_cmd, workdir):
        pdf.write_bytes(b"new")
        (workdir / "paper.log").write_text("Output written on paper.pdf (1 page).")

    attempts = []

    def no_lock(_fd, _operation):
        attempts.append(True)
        raise OSError(code, os.strerror(code))

    monkeypatch.setattr(fcntl, "flock", no_lock)
    calls = _engine(monkeypatch, write)
    result = LatexCapability(project_paths, LatexConfig(enabled=True, compile_timeout=0.02)).compile("paper.tex")

    assert attempts == [True]
    assert result["ok"] is not earlier
    assert len(calls) == (0 if earlier else 1)
    assert pdf.read_bytes() == (b"earlier" if earlier else b"new")
    if earlier:
        assert result["notes"] == [f"The LaTeX recovery files could not be accessed ({os.strerror(code)})."]


@pytest.mark.parametrize("copy_fails", [False, True])
def test_compile_restores_the_original_pdf_across_file_systems(
    monkeypatch: pytest.MonkeyPatch, project_paths: ProjectPaths, copy_fails: bool,
) -> None:
    root = project_paths.root
    (root / "paper.tex").write_text("\\documentclass{article}")
    pdf = root / "paper.pdf"
    pdf.write_bytes(b"earlier")

    def write(_cmd, workdir):
        pdf.write_bytes(b"failed output")
        (workdir / "paper.log").write_text("No pages of output.")
        return 1

    _engine(monkeypatch, write)
    real_replace = os.replace
    crossed = []

    def replace(src, dst):
        if Path(dst) == pdf and Path(src).parent != pdf.parent:
            crossed.append(True)
            raise OSError(errno.EXDEV, "Invalid cross-device link")
        return real_replace(src, dst)

    if copy_fails:
        def partial_copy(source, destination):
            destination.write(source.read(2))
            raise OSError(errno.ENOSPC, "No space left on device")

        monkeypatch.setattr(latex_module.shutil, "copyfileobj", partial_copy)
    monkeypatch.setattr(latex_module.os, "replace", replace)
    result = LatexCapability(project_paths, LatexConfig(enabled=True)).compile("paper.tex")

    assert crossed == []
    assert not result["ok"]
    assert pdf.read_bytes() == (b"failed output" if copy_fails else b"earlier")
    if copy_fails:
        copy, = project_paths.latex_compile_dir.rglob("previous.pdf")
        location = copy.relative_to(root).as_posix()
        assert (
            "The previous PDF at 'paper.pdf' could not be restored (No space left on device). "
            f"The recovery copy was kept at {location!r}."
        ) in result["notes"]
        assert copy.read_bytes() == b"earlier"
    assert not list(root.glob(".openphysics-pdf-*.tmp"))


@pytest.mark.parametrize("same_paper,holder_timeout", [(False, 2), (True, 2), (True, 0.05)])
def test_compiles_wait_only_for_the_same_paper_and_use_the_holders_budget(
    monkeypatch: pytest.MonkeyPatch, project_paths: ProjectPaths,
    same_paper: bool, holder_timeout: float,
) -> None:
    root = project_paths.root
    for name in ("first", "second"):
        (root / f"{name}.tex").write_text("\\documentclass{article}")
    entered = threading.Event()
    release = threading.Event()
    first_pass = True

    def write(cmd, workdir):
        nonlocal first_pass
        if first_pass:
            first_pass = False
            entered.set()
            assert release.wait(5)
        name = Path(cmd[-1]).stem
        (workdir / f"{name}.pdf").write_bytes(b"new")
        (workdir / f"{name}.log").write_text(f"Output written on {name}.pdf (1 page).")

    _engine(monkeypatch, write)
    holder = LatexCapability(project_paths, LatexConfig(enabled=True, compile_timeout=holder_timeout))
    waiter_timeout = 0.05 if holder_timeout == 2 else 4
    waiter = LatexCapability(project_paths, LatexConfig(enabled=True, compile_timeout=waiter_timeout))
    with ThreadPoolExecutor(2) as pool:
        first = pool.submit(holder.compile, "first.tex")
        try:
            assert entered.wait(5)
            second = pool.submit(waiter.compile, "first.tex" if same_paper else "second.tex")
            if same_paper and holder_timeout == 2:
                with pytest.raises(TimeoutError):
                    second.result(timeout=0.15)
            else:
                result = second.result(timeout=2)
                assert result["ok"] is not same_paper
                if same_paper:
                    assert result["notes"] == ["Another LaTeX compile is still running for this paper."]
        finally:
            release.set()
        assert first.result(timeout=5)["ok"]
        if same_paper and holder_timeout == 2:
            assert second.result(timeout=5)["ok"]


@pytest.mark.parametrize("earlier", [False, True], ids=["new-paper", "existing-pdf-guard"])
def test_an_unwritable_recovery_directory_needs_a_prior_pdf_to_refuse(
    monkeypatch: pytest.MonkeyPatch, project_paths: ProjectPaths, earlier: bool,
) -> None:
    root = project_paths.root
    (root / "paper.tex").write_text("\\documentclass{article}")
    pdf = root / "paper.pdf"
    if earlier:
        pdf.write_bytes(b"earlier")
    project_paths.openphysics_dir.mkdir(exist_ok=True)
    project_paths.latex_compile_dir.write_text("occupied")

    def write(_cmd, workdir):
        pdf.write_bytes(b"new")
        (workdir / "paper.log").write_text("Output written on paper.pdf (1 page).")

    _engine(monkeypatch, write)
    assert LatexCapability(project_paths, LatexConfig(enabled=True)).compile("paper.tex")["ok"] is not earlier
    assert pdf.read_bytes() == (b"earlier" if earlier else b"new")


def test_authoring_stashes_the_pdf_with_the_other_runtime_files(
    monkeypatch: pytest.MonkeyPatch, project_paths: ProjectPaths,
) -> None:
    root = project_paths.root
    marker = root / ".openphysics-marker"
    marker.mkdir()
    (marker / "marker.json").write_text(json.dumps({"kind": "openphysics-source-root", "version": 1}))
    (root / "paper.tex").write_text("\\documentclass{article}")
    (root / "paper.pdf").write_bytes(b"earlier")

    def fail(_cmd, workdir):
        copy, = project_paths.tmp_dir.rglob("previous.pdf")
        assert copy.read_bytes() == b"earlier"
        (workdir / "paper.pdf").write_bytes(b"failed")
        (workdir / "paper.log").write_text("No pages of output.")
        return 1

    _engine(monkeypatch, fail)
    assert not LatexCapability(project_paths, LatexConfig(enabled=True)).compile("paper.tex")["ok"]
    assert not list(project_paths.tmp_dir.rglob("previous.pdf"))
    assert not project_paths.openphysics_dir.exists()


def test_compile_distinguishes_a_directory_at_the_log_path(
    monkeypatch: pytest.MonkeyPatch, project_paths: ProjectPaths,
) -> None:
    root = project_paths.root
    (root / "paper.tex").write_text("\\documentclass{article}")
    (root / "paper.log").mkdir()
    calls = _engine(monkeypatch, lambda *_: None)

    result = LatexCapability(project_paths, LatexConfig(enabled=True)).compile("paper.tex")

    assert not result["ok"] and calls == []
    assert result["notes"] == ["The compile log at 'paper.log' is not a regular file."]


def test_occupied_prelude_name_is_explained_when_harvmac_stops(
    monkeypatch: pytest.MonkeyPatch, project_paths: ProjectPaths,
) -> None:
    root = project_paths.root
    (root / "paper.tex").write_text(_PLAIN_HARVMAC)
    held = root / _PRELUDE
    held.write_text("% someone's prelude")

    def write(cmd, workdir):
        (workdir / "paper.log").write_text("! Emergency stop.\n<read *>\n")

    _engine(monkeypatch, write)
    result = LatexCapability(project_paths, LatexConfig(enabled=True)).compile("paper.tex")

    assert not result["ok"]
    assert result["notes"] == [
        f"OpenPhysics skipped the plain-TeX prelude because {_PRELUDE!r} already exists."
    ]
    assert held.read_text() == "% someone's prelude"


@pytest.mark.parametrize("blocked", ["parent", "bib", "aux"])
def test_bibtex_names_the_inaccessible_input(
    monkeypatch: pytest.MonkeyPatch, project_paths: ProjectPaths, chmod, blocked: str,
) -> None:
    root = project_paths.root
    (root / "paper.tex").write_text("\\documentclass{article}")
    bib = root / "bibliography" / "refs.bib"
    bib.parent.mkdir()
    bib.write_text("@article{reference}")
    if blocked != "aux":
        chmod(bib.parent if blocked == "parent" else bib, 0)

    def write(cmd, workdir):
        (workdir / "paper.aux").write_text("\\bibdata{bibliography/refs}\n")
        if blocked == "aux":
            (workdir / "paper.aux").chmod(0)
        (workdir / "paper.log").write_text("Output written on paper.pdf (1 page).")
        (workdir / "paper.pdf").write_bytes(b"%PDF-new")

    calls = _engine(monkeypatch, write)
    result = LatexCapability(project_paths, LatexConfig(enabled=True)).compile("paper.tex")

    assert len(calls) == 1
    inaccessible = "paper.aux" if blocked == "aux" else "bibliography/refs.bib"
    assert result["notes"] == [
        f"OpenPhysics skipped BibTeX because {inaccessible!r} could not be accessed "
        "(Permission denied)."
    ]


def test_compile_retains_diagnostics_when_bibtex_exits_nonzero(
    monkeypatch: pytest.MonkeyPatch, project_paths: ProjectPaths,
) -> None:
    root = project_paths.root
    (root / "paper.tex").write_text("\\documentclass{article}")
    (root / "refs.bib").write_text("@article{reference}")

    def write(cmd, workdir):
        if Path(cmd[0]).name == "bibtex":
            return 1
        (workdir / "paper.aux").write_text("\\bibdata{refs}\n")
        (workdir / "paper.log").write_text("Output written on paper.pdf (1 page).")
        (workdir / "paper.pdf").write_bytes(b"%PDF-new")

    calls = _engine(monkeypatch, write)
    result = LatexCapability(project_paths, LatexConfig(enabled=True)).compile("paper.tex")

    assert not result["ok"] and len(calls) == 2
    assert result["notes"] == ["BibTeX exited with status 1."]
    assert (root / "paper.aux").is_file()
    assert (root / "paper.log").is_file()


@pytest.mark.parametrize("blocked", ["unreadable", "long-child"])
def test_new_document_preflights_every_copied_skeleton_entry(
    project_paths: ProjectPaths, chmod, blocked: str,
) -> None:
    root = project_paths.root
    skeleton = project_paths.templates_dir / "paper-skeleton"
    child = skeleton / "zzz" / ("q" * 100)
    child.parent.mkdir(parents=True)
    child.write_text("last entry")
    (skeleton / "aaa.txt").write_text("first entry")
    (skeleton / "main.tex").write_text("\\documentclass{article}")
    target = root / "output"
    if blocked == "unreadable":
        chmod(child, 0)
        expected = "The paper skeleton at"
        reason = "Permission denied"
    else:
        if not hasattr(os, "pathconf"):
            pytest.skip("needs POSIX path limits")
        target = root
        limit = os.pathconf(root, "PC_PATH_MAX") - 40
        while len(os.fsencode(target)) + 201 <= limit:
            target /= "d" * 200
        target /= "d" * (limit - len(os.fsencode(target)) - 1)
        expected = "The document path"
        reason = "File name too long"

    with pytest.raises(OpenPhysicsError) as raised:
        LatexCapability(project_paths, LatexConfig(enabled=True)).new_document(
            target.relative_to(root).as_posix()
        )

    assert str(raised.value).startswith(expected)
    assert str(raised.value).endswith(f"({reason}).")
    assert child.name in str(raised.value)
    assert not target.exists()


@pytest.mark.parametrize("kind", ["unsearchable", "long"])
def test_new_document_reports_an_inaccessible_destination(
    project_paths: ProjectPaths, chmod, kind: str,
) -> None:
    root = project_paths.root
    parent = root / "locked"
    parent.mkdir()
    if kind == "unsearchable":
        chmod(parent, 0)
        destination = "locked/paper"
        reason = "Permission denied"
    else:
        destination = "x" * 300
        reason = "File name too long"

    with pytest.raises(OpenPhysicsError) as raised:
        LatexCapability(project_paths, LatexConfig(enabled=True)).new_document(destination)

    assert str(raised.value) == f"The document path {destination!r} could not be accessed ({reason})."


def test_new_document_reports_an_inaccessible_project_skeleton(
    project_paths: ProjectPaths, chmod,
) -> None:
    skeleton = project_paths.templates_dir / "paper-skeleton"
    skeleton.mkdir(parents=True)
    (skeleton / "main.tex").write_text("the person's skeleton")
    chmod(skeleton, 0)

    with pytest.raises(OpenPhysicsError) as raised:
        LatexCapability(project_paths, LatexConfig(enabled=True)).new_document("paper")

    assert str(raised.value) == (
        "The paper skeleton at '.openphysics/templates/paper-skeleton' could not be accessed "
        "(Permission denied)."
    )
    assert not (project_paths.root / "paper").exists()


def test_compile_tells_a_source_whose_stat_fails(
    monkeypatch: pytest.MonkeyPatch, project_paths: ProjectPaths
) -> None:
    tex = project_paths.root / "papers" / "draft.tex"
    tex.parent.mkdir()
    tex.write_text("\\documentclass{article}")
    failing_stat(monkeypatch, _real(tex))

    with pytest.raises(OpenPhysicsError) as raised:
        LatexCapability(project_paths, LatexConfig(enabled=True)).compile("papers/draft.tex")

    assert not isinstance(raised.value, (NotFoundError, ValidationError))
    assert str(raised.value) == (
        "The .tex file at 'papers/draft.tex' could not be accessed (Input/output error)."
    )


def test_compile_names_a_source_that_can_be_inspected_but_not_read(
    project_paths: ProjectPaths, chmod,
) -> None:
    tex = project_paths.root / "paper.tex"
    tex.write_text("\\documentclass{article}")
    chmod(tex, 0)
    with pytest.raises(OpenPhysicsError) as raised:
        LatexCapability(project_paths, LatexConfig(enabled=True)).compile("paper.tex")
    assert str(raised.value) == "The .tex file at 'paper.tex' could not be accessed (Permission denied)."


@needs_enforced_modes
def test_compile_tells_a_source_in_a_folder_that_cannot_be_searched(
    project_paths: ProjectPaths,
) -> None:
    tex = project_paths.root / "papers" / "draft.tex"
    tex.parent.mkdir()
    tex.write_text("\\documentclass{article}")

    with locked(tex.parent):
        with pytest.raises(OpenPhysicsError) as raised:
            LatexCapability(project_paths, LatexConfig(enabled=True)).compile("papers/draft.tex")

    assert not isinstance(raised.value, (NotFoundError, ValidationError))
    assert str(raised.value) == (
        "The .tex file at 'papers/draft.tex' could not be accessed (Permission denied)."
    )


_PLAIN = "\\magnification=1200\n$$ a = b \\eqno(1) $$\n\\bye\n"


def _plain_tex_compile(project_paths: ProjectPaths, engine: str | None) -> dict:
    (project_paths.root / "paper.tex").write_text(_PLAIN)
    config = LatexConfig(enabled=True, plain_tex_engine_path=engine)
    return LatexCapability(project_paths, config).compile("paper.tex")


def test_compile_tells_a_plain_tex_engine_path_that_could_not_be_inspected(
    monkeypatch: pytest.MonkeyPatch, project_paths: ProjectPaths, tmp_path: Path
) -> None:
    engine = tmp_path / "tex" / "pdftex"
    failing_stat(monkeypatch, engine)

    result = _plain_tex_compile(project_paths, str(engine))

    assert result == {
        "ok": False,
        "error": "plain_tex_engine_not_found",
        "detail": (
            "This document is plain TeX, which compiles under pdftex rather than a "
            "LaTeX engine, and the pdftex named by "
            f"capabilities.latex.plain_tex_engine_path, {engine}, could not be "
            "accessed (Input/output error)."
        ),
    }


def test_compile_inspects_a_plain_tex_engine_path_with_a_tilde_as_its_lookup_expands_it(
    monkeypatch: pytest.MonkeyPatch, project_paths: ProjectPaths, tmp_path: Path
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.chdir(tmp_path)
    failing_stat(monkeypatch, tmp_path / "tex" / "pdftex")

    result = _plain_tex_compile(project_paths, "~/tex/pdftex")

    assert result["error"] == "plain_tex_engine_not_found"
    assert result["detail"].endswith(
        "capabilities.latex.plain_tex_engine_path, ~/tex/pdftex, could not be accessed "
        "(Input/output error)."
    )


@needs_enforced_modes
def test_compile_tells_a_plain_tex_engine_path_under_a_folder_that_cannot_be_searched(
    project_paths: ProjectPaths, tmp_path: Path
) -> None:
    engine = tmp_path / "tex" / "pdftex"
    engine.parent.mkdir()
    engine.write_text("#!/bin/sh\n")

    with locked(engine.parent):
        result = _plain_tex_compile(project_paths, str(engine))

    assert result["error"] == "plain_tex_engine_not_found"
    assert result["detail"].endswith(f"{engine}, could not be accessed (Permission denied).")


@pytest.mark.parametrize("kind", ["absent", "loop"])
def test_compile_over_a_plain_tex_engine_path_absent_or_looping_gives_todays_detail(
    project_paths: ProjectPaths, tmp_path: Path, kind: str
) -> None:
    engine = tmp_path / "pdftex"
    if kind == "loop":
        loop(engine)

    result = _plain_tex_compile(project_paths, str(engine))

    assert result["error"] == "plain_tex_engine_not_found"
    assert result["detail"].startswith(
        "This document is plain TeX, which compiles under pdftex rather than a "
        "LaTeX engine, and no pdftex was found"
    )


def test_compile_of_a_path_through_a_loop_of_links_is_the_refusal_of_a_missing_file(
    project_paths: ProjectPaths,
) -> None:
    loop(project_paths.root / "looping")

    with pytest.raises(NotFoundError) as raised:
        LatexCapability(project_paths, LatexConfig(enabled=True)).compile("looping/x.tex")

    assert str(raised.value) == "No .tex file at 'looping/x.tex'."


def test_new_document_through_a_loop_of_links_is_refused_as_no_folder(
    project_paths: ProjectPaths,
) -> None:
    loop(project_paths.root / "looping")

    with pytest.raises(ValidationError) as raised:
        LatexCapability(project_paths, LatexConfig(enabled=True)).new_document("looping")

    assert str(raised.value) == "'looping' runs through an entry that is not a folder."
