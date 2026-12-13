from __future__ import annotations

import contextlib
import os
import subprocess
import sys
import tempfile
import threading
from collections.abc import Iterator
from pathlib import Path

import pytest

from openphysics.capabilities.latex import (
    LatexCapability,
    LatexConfig,
    _SUPPORTED_LATEX_ENGINES,
)
from openphysics.capabilities.latex import version as latex_module
from openphysics.errors import ConflictError, NotFoundError, ValidationError
from openphysics.project import ProjectPaths


def _a_mode_0_file_is_unreadable() -> bool:
    """Whether this host refuses the user a file of mode 0."""
    with tempfile.TemporaryDirectory() as folder:
        probe = Path(folder) / "probe"
        probe.write_text("probe")
        probe.chmod(0)
        try:
            with open(probe, "rb"):
                return False
        except PermissionError:
            return True
        finally:
            probe.chmod(0o600)


def _the_file_system_holds(name: str) -> bool:
    try:
        name.encode(sys.getfilesystemencoding())
    except UnicodeEncodeError:
        return False
    return True


needs_links = pytest.mark.skipif(os.name != "posix", reason="symlink semantics are POSIX here")
needs_unreadable = pytest.mark.skipif(
    os.name != "posix" or not _a_mode_0_file_is_unreadable(),
    reason="needs a file the user cannot read",
)
needs_a_non_ascii_name = pytest.mark.skipif(
    not _the_file_system_holds("ſections"),
    reason="needs a file system encoding that holds a non-ASCII name",
)


def test_supported_engines_allowlist() -> None:
    # Pin the contract: dropdown UI binds to this tuple.
    assert _SUPPORTED_LATEX_ENGINES == ("pdflatex", "xelatex", "lualatex")


def test_readiness_pass_when_engine_available(
    monkeypatch: pytest.MonkeyPatch, project_paths: ProjectPaths
) -> None:
    monkeypatch.setattr(latex_module, "find_executable", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(latex_module, "probe_executable_usable", lambda path: True)
    cap = LatexCapability(project_paths, LatexConfig(enabled=True, engine="pdflatex"))
    checks = cap.readiness_checks()
    assert len(checks) == 1
    assert checks[0].status == "ready"
    assert "pdflatex" in checks[0].message
    assert "/usr/bin/pdflatex" in checks[0].message


@pytest.mark.skipif(os.name != "posix", reason="POSIX test executable")
def test_auto_mode_resolves_an_explicit_engine_under_home(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, project_paths: ProjectPaths,
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    engine = tmp_path / "pdflatex"
    engine.write_text("#!/bin/sh\necho 'pdfTeX'\n")
    engine.chmod(0o755)
    cap = LatexCapability(project_paths, LatexConfig(engine="~/pdflatex"))

    assert cap.engine_argv() == [str(engine)]
    assert cap.host_readiness_checks()[0].status == "ready"


@pytest.mark.skipif(os.name != "posix", reason="POSIX test executables")
@pytest.mark.parametrize("mode", ["auto", "binary", "script"])
def test_readiness_and_compile_use_the_project_relative_engine(
    project_paths: ProjectPaths, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str,
) -> None:
    setting = "tools/pdflatex"
    daemon = tmp_path / "daemon"
    document = project_paths.root / "write-up"
    for folder, sentinel in ((daemon, "daemon"), (document, "document"), (project_paths.root, "project")):
        executable = folder / setting
        executable.parent.mkdir(parents=True)
        executable.write_text(
            "#!/bin/sh\n"
            "if [ \"$1\" = --version ]; then echo test-engine; exit 0; fi\n"
            f"echo {sentinel} > selected-engine\n"
            ": > paper.pdf\n"
            "echo 'Output written on paper.pdf (1 page).' > paper.log\n"
        )
        executable.chmod(0o755)
    (document / "paper.tex").write_text(r"\documentclass{article}\begin{document}Hello\end{document}")
    monkeypatch.chdir(daemon)
    settings = {
        "auto": {"engine": setting},
        "binary": {"latex_path": setting},
        "script": {"latex_command": [setting]},
    }
    cap = LatexCapability(project_paths, LatexConfig(operating_mode=mode, **settings[mode]))

    row = cap.host_readiness_checks()[0]
    assert row.status == "ready"
    assert str(project_paths.root / setting) in row.message
    assert cap.compile("write-up/paper.tex")["ok"]
    assert (document / "selected-engine").read_text().strip() == "project"


def test_readiness_fail_when_engine_missing(
    monkeypatch: pytest.MonkeyPatch, project_paths: ProjectPaths
) -> None:
    monkeypatch.setattr(latex_module, "find_executable", lambda name: None)
    cap = LatexCapability(project_paths, LatexConfig(enabled=True, engine="xelatex"))
    checks = cap.readiness_checks()
    assert len(checks) == 1
    assert checks[0].status == "blocking"
    assert checks[0].id == "capability_latex_executable"
    assert "xelatex" in checks[0].message


def test_readiness_fail_when_engine_unsupported(
    monkeypatch: pytest.MonkeyPatch, project_paths: ProjectPaths
) -> None:
    monkeypatch.setattr(latex_module, "find_executable", lambda name: "/should-not-be-called")
    cap = LatexCapability(project_paths, LatexConfig(enabled=True, engine="tectonic"))
    checks = cap.readiness_checks()
    assert len(checks) == 1
    assert checks[0].status == "warning"
    assert checks[0].id == "capability_latex_engine_unsupported"
    assert "tectonic" in checks[0].message


def test_readiness_pass_when_disabled(project_paths: ProjectPaths) -> None:
    cap = LatexCapability(project_paths, LatexConfig(enabled=False, engine="pdflatex"))
    checks = cap.readiness_checks()
    assert len(checks) == 1
    assert checks[0].status == "ready"
    assert checks[0].id == "capability_latex_disabled"


def test_latex_config_from_project_uses_defaults(project_paths: ProjectPaths) -> None:
    config = LatexConfig.from_project(project_paths)
    assert config.enabled is True
    assert config.engine == "pdflatex"


def test_latex_config_from_project_honours_overrides(tmp_path: Path) -> None:
    root = tmp_path / "project"
    root.mkdir()
    (root / ".git").mkdir()
    paths = ProjectPaths(root)
    paths.save_config(
        {
            "capabilities": {"latex": {"enabled": True, "engine": "xelatex"}},
        }
    )
    config = LatexConfig.from_project(paths)
    assert config.engine == "xelatex"


def test_latex_config_default_compile_timeout() -> None:
    assert LatexConfig().compile_timeout == 120


# --------------------------------------------------------------------------- #
# compile()                                                                   #
# --------------------------------------------------------------------------- #


def _fake_engine(monkeypatch: pytest.MonkeyPatch, write):
    """Patch the engine lookup + noninteractive run; ``write`` fakes output."""
    monkeypatch.setattr(latex_module, "find_executable", lambda name, **k: f"/usr/bin/{name}")
    calls: list[list[str]] = []

    def fake_run(cmd, **kwargs):
        assert kwargs["stdin"] is latex_module.subprocess.DEVNULL
        calls.append(cmd)
        write(cmd, Path(kwargs["cwd"]))
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(latex_module.subprocess, "run", fake_run)
    return calls


def test_compile_success_cleans_aux_and_keeps_pdf(
    monkeypatch: pytest.MonkeyPatch, project_paths: ProjectPaths
) -> None:
    tex = project_paths.root / "papers" / "draft.tex"
    tex.parent.mkdir(parents=True)
    tex.write_text("\\documentclass{article}\\begin{document}hi\\end{document}")

    def write(cmd, workdir):
        (workdir / "draft.log").write_text("This is pdfTeX\nOutput written on draft.pdf (1 page).")
        (workdir / "draft.aux").write_text("\\relax\n")
        (workdir / "draft.pdf").write_bytes(b"%PDF-1.5")

    _fake_engine(monkeypatch, write)
    cap = LatexCapability(project_paths, LatexConfig(enabled=True, engine="pdflatex"))
    result = cap.compile("papers/draft.tex")

    assert result["ok"] is True
    assert result["pdf"] == "papers/draft.pdf"
    assert (tex.parent / "draft.pdf").is_file()
    assert not (tex.parent / "draft.log").exists()
    assert not (tex.parent / "draft.aux").exists()


def test_compile_success_keeps_the_log_when_bad_boxes_were_reported(
    monkeypatch: pytest.MonkeyPatch, project_paths: ProjectPaths
) -> None:
    """`is_clean` asks only about errors, unresolved refs and rerun advice, so a
    document with forty overfull hboxes compiles successfully — and the log is
    the only file that says which source file and line each one belongs to."""
    tex = project_paths.root / "papers" / "draft.tex"
    tex.parent.mkdir(parents=True)
    tex.write_text("\\documentclass{article}\\begin{document}hi\\end{document}")

    def write(cmd, workdir):
        (workdir / "draft.log").write_text(
            "This is pdfTeX\n"
            "Overfull \\hbox (12.0pt too wide) in paragraph at lines 340--352\n"
            "Output written on draft.pdf (1 page).\n"
        )
        (workdir / "draft.aux").write_text("\\relax\n")
        (workdir / "draft.pdf").write_bytes(b"%PDF-1.5")

    _fake_engine(monkeypatch, write)
    cap = LatexCapability(project_paths, LatexConfig(enabled=True, engine="pdflatex"))
    result = cap.compile("papers/draft.tex")

    assert result["ok"] is True
    assert result["report"]["bad_boxes"]
    assert result["log_path"] == "papers/draft.log"
    assert (tex.parent / "draft.log").is_file()
    # Every other aux artifact still goes.
    assert not (tex.parent / "draft.aux").exists()


def test_compile_success_keeps_the_log_when_only_warnings_were_reported(
    monkeypatch: pytest.MonkeyPatch, project_paths: ProjectPaths
) -> None:
    tex = project_paths.root / "draft.tex"
    tex.write_text("\\documentclass{article}")

    def write(cmd, workdir):
        (workdir / "draft.log").write_text(
            "This is pdfTeX\n"
            "Package hyperref Warning: Token not allowed in a PDF string.\n"
            "Output written on draft.pdf (1 page).\n"
        )
        (workdir / "draft.pdf").write_bytes(b"%PDF-1.5")

    _fake_engine(monkeypatch, write)
    cap = LatexCapability(project_paths, LatexConfig(enabled=True, engine="pdflatex"))
    result = cap.compile("draft.tex")

    assert result["ok"] is True
    assert result["report"]["other_warnings"]
    assert result["log_path"] == "draft.log"
    assert (project_paths.root / "draft.log").is_file()


def test_compile_failure_leaves_log_behind(
    monkeypatch: pytest.MonkeyPatch, project_paths: ProjectPaths
) -> None:
    tex = project_paths.root / "draft.tex"
    tex.write_text("\\documentclass{article}")

    def write(cmd, workdir):
        (workdir / "draft.log").write_text("! Undefined control sequence.\nl.5 \\foo\n")
        (workdir / "draft.aux").write_text("\\relax\n")

    _fake_engine(monkeypatch, write)
    cap = LatexCapability(project_paths, LatexConfig(enabled=True, engine="pdflatex"))
    result = cap.compile("draft.tex")

    assert result["ok"] is False
    assert result["report"]["errors"]
    assert result["log_path"] == "draft.log"
    assert (project_paths.root / "draft.log").is_file()


def test_compile_report_carries_hard_wrapped_messages_whole(
    monkeypatch: pytest.MonkeyPatch, project_paths: ProjectPaths
) -> None:
    """The agent acts on ``compile_latex``'s parsed report, so a message TeX
    hard-wrapped at ``max_print_line`` must reach it intact. Truncated, the report
    shows a package filename with no extension and drops the words that name the
    fault ("not found")."""
    tex = project_paths.root / "draft.tex"
    tex.write_text("\\documentclass{article}")

    # Verbatim from a real pdflatex run on a missing-package document.
    wrapped_log = (
        "! LaTeX Error: File `averyveryverylongpackagenamethatdoesnotexistanywhereatall.\n"
        "sty' not found.\n"
    )

    def write(cmd, workdir):
        (workdir / "draft.log").write_text(wrapped_log)

    _fake_engine(monkeypatch, write)
    cap = LatexCapability(project_paths, LatexConfig(enabled=True, engine="pdflatex"))
    result = cap.compile("draft.tex")

    assert result["report"]["errors"][0]["message"].endswith("sty' not found.")


def test_compile_reports_missing_engine(
    monkeypatch: pytest.MonkeyPatch, project_paths: ProjectPaths
) -> None:
    monkeypatch.setattr(latex_module, "find_executable", lambda name, **k: None)
    tex = project_paths.root / "draft.tex"
    tex.write_text("\\documentclass{article}\n\\begin{document}x\\end{document}\n")
    cap = LatexCapability(project_paths, LatexConfig(enabled=True, engine="pdflatex"))
    assert cap.compile("draft.tex") == {"ok": False, "error": "engine_not_found"}


def test_compile_refuses_a_source_of_no_recognizable_format(
    project_paths: ProjectPaths,
) -> None:
    """Routing by format means a file that is neither LaTeX nor plain TeX has no
    engine to pick. Saying so beats compiling it as LaTeX and returning a log
    full of errors about the wrong format."""
    tex = project_paths.root / "fragment.tex"
    tex.write_text("A fragment meant to be \\input by something else.\n")
    cap = LatexCapability(project_paths, LatexConfig(enabled=True))
    result = cap.compile("fragment.tex")
    assert result["ok"] is False
    assert result["error"] == "unsupported_format"
    assert "plain-TeX" in result["detail"]


def test_compile_routes_a_plain_tex_source_to_pdftex(
    monkeypatch: pytest.MonkeyPatch, project_paths: ProjectPaths
) -> None:
    """A plain-TeX document compiles under pdftex, never under a LaTeX engine:
    a LaTeX engine cannot typeset it at all."""
    tex = project_paths.root / "paper.tex"
    tex.write_text("\\magnification=1200\n$$ a = b \\eqno(1) $$\n\\bye\n")
    seen: list[list[str]] = []

    def fake_run(cmd, **kwargs):
        seen.append(list(cmd))
        workdir = Path(kwargs["cwd"])
        (workdir / "paper.log").write_text("Output written on paper.pdf (1 page).")
        (workdir / "paper.pdf").write_bytes(b"%PDF-1.5")
        return subprocess.CompletedProcess(cmd, 0, b"", b"")

    monkeypatch.setattr(
        latex_module.LatexCapability, "resolve_plain_tex_engine", lambda self: "/usr/bin/pdftex"
    )
    monkeypatch.setattr(latex_module.subprocess, "run", fake_run)
    result = cap_compile(project_paths, "paper.tex")
    assert result["ok"] is True
    assert result["engine"] == "pdftex"
    assert seen[0][0] == "/usr/bin/pdftex"
    assert "-no-shell-escape" in seen[0]


def test_compile_reports_a_missing_plain_tex_engine_by_name(
    monkeypatch: pytest.MonkeyPatch, project_paths: ProjectPaths
) -> None:
    tex = project_paths.root / "paper.tex"
    tex.write_text("\\magnification=1200\n$$ a = b \\eqno(1) $$\n\\bye\n")
    monkeypatch.setattr(
        latex_module.LatexCapability, "resolve_plain_tex_engine", lambda self: None
    )
    result = cap_compile(project_paths, "paper.tex")
    assert result["ok"] is False
    assert result["error"] == "plain_tex_engine_not_found"
    assert "pdftex" in result["detail"]


def cap_compile(project_paths: ProjectPaths, path: str) -> dict:
    return LatexCapability(project_paths, LatexConfig(enabled=True)).compile(path)


def test_compile_runs_bibtex_when_database_present(
    monkeypatch: pytest.MonkeyPatch, project_paths: ProjectPaths
) -> None:
    tex = project_paths.root / "papers" / "draft.tex"
    tex.parent.mkdir(parents=True)
    tex.write_text("\\documentclass{article}")
    (project_paths.root / "literature").mkdir()
    (project_paths.root / "literature" / "references.bib").write_text("@article{k, title={T}}\n")

    def write(cmd, workdir):
        (workdir / "draft.log").write_text("Output written on draft.pdf (1 page).")
        (workdir / "draft.aux").write_text("\\bibdata{../literature/references}\n")
        (workdir / "draft.pdf").write_bytes(b"%PDF-1.5")

    calls = _fake_engine(monkeypatch, write)
    cap = LatexCapability(project_paths, LatexConfig(enabled=True, engine="pdflatex"))
    result = cap.compile("papers/draft.tex")

    assert result["ok"] is True
    assert any(cmd[0].endswith("bibtex") for cmd in calls)


def test_compile_skips_bibtex_when_database_missing(
    monkeypatch: pytest.MonkeyPatch, project_paths: ProjectPaths
) -> None:
    tex = project_paths.root / "draft.tex"
    tex.write_text("\\documentclass{article}")

    def write(cmd, workdir):
        (workdir / "draft.log").write_text("Output written on draft.pdf (1 page).")
        (workdir / "draft.aux").write_text("\\bibdata{references}\n")
        (workdir / "draft.pdf").write_bytes(b"%PDF-1.5")

    calls = _fake_engine(monkeypatch, write)
    cap = LatexCapability(project_paths, LatexConfig(enabled=True, engine="pdflatex"))
    result = cap.compile("draft.tex")

    assert result["ok"] is True
    assert not any(cmd[0].endswith("bibtex") for cmd in calls)
    assert any("bibliography skipped" in note for note in result.get("notes", []))


def test_compile_rejects_path_outside_root(
    monkeypatch: pytest.MonkeyPatch, project_paths: ProjectPaths
) -> None:
    from openphysics.errors import ValidationError

    monkeypatch.setattr(latex_module, "find_executable", lambda name, **k: f"/usr/bin/{name}")
    cap = LatexCapability(project_paths, LatexConfig(enabled=True, engine="pdflatex"))
    with pytest.raises(ValidationError):
        cap.compile("../escape.tex")


def test_compile_env_includes_bundled_bst(project_paths: ProjectPaths) -> None:
    cap = LatexCapability(project_paths, LatexConfig())
    env = cap._compile_env(project_paths.root)
    # The checkout ships templates/bst/, so BSTINPUTS is prepended with a
    # trailing separator (keeps kpathsea's default search on the end).
    assert "BSTINPUTS" in env
    assert "bst" in env["BSTINPUTS"]
    assert env["BSTINPUTS"].split(os.pathsep)[0].endswith("bst")


def test_compile_env_appends_the_vendored_tex_tree(project_paths: ProjectPaths) -> None:
    """The two shipped trees pull in opposite directions on purpose: the
    bundled `bst/` leads, because the paper skeleton is written against those
    styles; the vendored TeX tree trails the default-expansion marker, because
    it only ever rescues a file the user does not have."""
    cap = LatexCapability(project_paths, LatexConfig())
    elements = cap._compile_env(project_paths.root)["TEXINPUTS"].split(os.pathsep)
    assert elements[0] == str(project_paths.root)
    vendored = [i for i, part in enumerate(elements) if "vendored_texmf" in part]
    assert vendored and elements.index("") < vendored[0]


# --------------------------------------------------------------------------- #
# new_document()                                                              #
# --------------------------------------------------------------------------- #


def _seed_override_skeleton(
    paths: ProjectPaths,
    main_body: str = "\\documentclass{article}\n\\bibliography{<OPENPHYSICS_BIB>}\n",
) -> None:
    root = paths.templates_dir / "paper-skeleton"
    (root / "sections").mkdir(parents=True, exist_ok=True)
    (root / "img").mkdir(parents=True, exist_ok=True)
    (root / "sections" / ".gitkeep").write_text("")
    (root / "main.tex").write_text(main_body)


def test_new_document_scaffolds_tree_and_wires_bibliography(project_paths: ProjectPaths) -> None:
    _seed_override_skeleton(project_paths)
    cap = LatexCapability(project_paths, LatexConfig())
    result = cap.new_document("papers/mypaper")

    root = project_paths.root / "papers" / "mypaper"
    main = (root / "main.tex").read_text(encoding="utf-8")
    assert "<OPENPHYSICS_BIB>" not in main
    assert "\\bibliography{../../literature/references}" in main
    assert (root / "sections").is_dir()
    assert (root / "img").is_dir()
    assert not (root / "sections" / ".gitkeep").exists()  # .gitkeep filtered out
    assert not (root / "bib.bib").exists()  # no local bib — consolidated only
    assert result["path"] == "papers/mypaper"
    assert result["main"] == "papers/mypaper/main.tex"
    assert result["bibliography"] == "../../literature/references"


def test_new_document_uses_bundled_master_without_override(project_paths: ProjectPaths) -> None:
    # No override seeded → copies the real bundled paper-skeleton (R.'s style).
    cap = LatexCapability(project_paths, LatexConfig())
    result = cap.new_document("papers/mypaper")

    main = (project_paths.root / "papers" / "mypaper" / "main.tex").read_text(encoding="utf-8")
    assert "<OPENPHYSICS_BIB>" not in main
    assert "\\bibliography{../../literature/references}" in main
    assert result["main"] == "papers/mypaper/main.tex"


def test_new_document_does_not_refuse_an_existing_folder(project_paths: ProjectPaths) -> None:
    _seed_override_skeleton(project_paths)
    existing = project_paths.root / "papers"
    existing.mkdir()
    (existing / "keep").write_text("x")
    cap = LatexCapability(project_paths, LatexConfig())
    result = cap.new_document("papers")
    assert result["main"] == "papers/main.tex"
    assert (existing / "main.tex").is_file()
    assert (existing / "keep").read_text() == "x"


def test_new_document_rejects_path_outside_root(project_paths: ProjectPaths) -> None:
    from openphysics.errors import ValidationError

    _seed_override_skeleton(project_paths)
    cap = LatexCapability(project_paths, LatexConfig())
    with pytest.raises(ValidationError):
        cap.new_document("../escape")


def _cap(paths: ProjectPaths) -> LatexCapability:
    return LatexCapability(paths, LatexConfig())


def _snapshot(root: Path) -> dict[str, str]:
    """Every entry under ``root``, links read and never followed."""
    entries: dict[str, str] = {}

    def walk(folder: str) -> None:
        for entry in os.scandir(folder):
            rel = os.path.relpath(entry.path, root)
            if entry.is_symlink():
                entries[rel] = "link:" + os.readlink(entry.path)
            elif entry.is_dir():
                entries[rel] = "folder"
                walk(entry.path)
            else:
                entries[rel] = "file:" + Path(entry.path).read_text()

    walk(str(root))
    return entries


@pytest.mark.parametrize("state", ["missing", "empty", "holds other files"])
def test_new_document_without_a_name_scaffolds_into_the_folder(
    project_paths: ProjectPaths, state: str
) -> None:
    _seed_override_skeleton(project_paths)
    folder = project_paths.root / "write-up"
    if state != "missing":
        folder.mkdir()
    if state == "holds other files":
        (folder / "notes.md").write_text("keep")
        (folder / "drafts").mkdir()

    result = _cap(project_paths).new_document("write-up")

    assert result == {
        "path": "write-up",
        "main": "write-up/main.tex",
        "bibliography": "../literature/references",
    }
    assert "\\bibliography{../literature/references}" in (folder / "main.tex").read_text()
    assert (folder / "sections").is_dir()
    assert (folder / "img").is_dir()
    assert not (folder / "sections" / ".gitkeep").exists()
    if state == "holds other files":
        assert (folder / "notes.md").read_text() == "keep"
        assert os.listdir(folder / "drafts") == []


@pytest.mark.parametrize(
    "entry", ["main.tex", "Main.tex", pytest.param("a dangling link", marks=needs_links)]
)
def test_new_document_without_a_name_refuses_an_existing_main(
    project_paths: ProjectPaths, entry: str
) -> None:
    _seed_override_skeleton(project_paths)
    folder = project_paths.root / "write-up"
    folder.mkdir()
    outside = project_paths.root.parent / "elsewhere.tex"
    if entry == "a dangling link":
        entry = "main.tex"
        (folder / entry).symlink_to(outside)
    else:
        (folder / entry).write_text("mine")
    before = _snapshot(project_paths.root.parent)

    with pytest.raises(ConflictError) as refused:
        _cap(project_paths).new_document("write-up")

    assert str(refused.value) == f"Refusing to overwrite existing 'write-up/{entry}'."
    assert _snapshot(project_paths.root.parent) == before
    assert not os.path.lexists(outside)


@pytest.mark.parametrize(
    "held", ["sections", "Sections", pytest.param("ſections", marks=needs_a_non_ascii_name)]
)
def test_new_document_without_a_name_leaves_an_existing_skeleton_entry_alone(
    project_paths: ProjectPaths, held: str
) -> None:
    _seed_override_skeleton(project_paths)
    (project_paths.templates_dir / "paper-skeleton" / "sections" / "example.tex").write_text(
        "skeleton"
    )
    folder = project_paths.root / "write-up"
    (folder / held).mkdir(parents=True)
    (folder / held / "intro.tex").write_text("mine")

    _cap(project_paths).new_document("write-up")

    assert sorted(os.listdir(folder)) == sorted([held, "img", "main.tex"])
    assert os.listdir(folder / held) == ["intro.tex"]
    assert (folder / held / "intro.tex").read_text() == "mine"


def test_new_document_without_a_name_leaves_an_entry_that_appears_after_it_decided(
    project_paths: ProjectPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed_override_skeleton(project_paths)
    (project_paths.templates_dir / "paper-skeleton" / "sections" / "example.tex").write_text(
        "skeleton"
    )
    folder = project_paths.root / "write-up"
    real_plan = LatexCapability._plan_document

    def plan_then_race(self, path, name):
        plan = real_plan(self, path, name)
        (folder / "sections").mkdir(parents=True)
        (folder / "sections" / "intro.tex").write_text("theirs")
        return plan

    monkeypatch.setattr(LatexCapability, "_plan_document", plan_then_race)
    _cap(project_paths).new_document("write-up")

    assert os.listdir(folder / "sections") == ["intro.tex"]
    assert (folder / "main.tex").is_file()


@pytest.mark.parametrize("kind", ["a file", pytest.param("a dangling link", marks=needs_links)])
def test_new_document_without_a_name_leaves_a_top_level_file_that_appears_after_it_decided(
    project_paths: ProjectPaths, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    _seed_override_skeleton(project_paths)
    (project_paths.templates_dir / "paper-skeleton" / "macros.tex").write_text("skeleton")
    folder = project_paths.root / "write-up"
    outside = project_paths.root.parent / "outside-macros.tex"
    real_plan = LatexCapability._plan_document

    def plan_then_race(self, path, name):
        plan = real_plan(self, path, name)
        folder.mkdir(parents=True)
        if kind == "a dangling link":
            (folder / "macros.tex").symlink_to(outside)
        else:
            (folder / "macros.tex").write_text("theirs")
        return plan

    monkeypatch.setattr(LatexCapability, "_plan_document", plan_then_race)
    _cap(project_paths).new_document("write-up")

    if kind == "a dangling link":
        assert os.readlink(folder / "macros.tex") == str(outside)
        assert not os.path.lexists(outside)
    else:
        assert (folder / "macros.tex").read_text() == "theirs"
    assert (folder / "main.tex").is_file()


@pytest.mark.parametrize("kind", [pytest.param("a dangling link", marks=needs_links), "a file"])
def test_new_document_without_a_name_leaves_an_entry_named_like_a_skeleton_folder(
    project_paths: ProjectPaths, kind: str
) -> None:
    _seed_override_skeleton(project_paths)
    folder = project_paths.root / "write-up"
    folder.mkdir()
    outside = project_paths.root.parent / "outside-sections"
    if kind == "a dangling link":
        (folder / "sections").symlink_to(outside, target_is_directory=True)
    else:
        (folder / "sections").write_text("mine")

    _cap(project_paths).new_document("write-up")

    if kind == "a dangling link":
        assert os.readlink(folder / "sections") == str(outside)
        assert not os.path.lexists(outside)
    else:
        assert (folder / "sections").read_text() == "mine"
    assert (folder / "img").is_dir()
    assert (folder / "main.tex").is_file()


def test_new_document_copies_every_entry_of_a_projects_own_skeleton(
    project_paths: ProjectPaths,
) -> None:
    _seed_override_skeleton(project_paths)
    (project_paths.templates_dir / "paper-skeleton" / "macros.tex").write_text("\\newcommand{\\x}{}")
    cap = _cap(project_paths)

    cap.new_document("write-up")
    cap.new_document("write-up", name="paper")

    for folder in (project_paths.root / "write-up", project_paths.root / "write-up" / "paper"):
        assert (folder / "macros.tex").read_text() == "\\newcommand{\\x}{}"
        assert (folder / "sections").is_dir()
        assert (folder / "img").is_dir()
    assert (project_paths.root / "write-up" / "paper" / "paper.tex").is_file()


@pytest.mark.skipif(os.name != "posix", reason="POSIX file modes")
@pytest.mark.parametrize("name", [None, "draft"])
def test_skeleton_copies_get_the_process_creation_modes(
    project_paths: ProjectPaths, name: str | None,
) -> None:
    _seed_override_skeleton(project_paths)
    skeleton = project_paths.templates_dir / "paper-skeleton"
    nested = skeleton / "sections" / "nested"
    nested.mkdir()
    files = (skeleton / "macros.tex", nested / "appendix.tex")
    for path in files:
        path.write_text("copied")
        path.chmod(0o444)
    folders = (skeleton / "sections", skeleton / "img", nested)
    for path in folders:
        path.chmod(0o555)

    previous_umask = os.umask(0o027)
    try:
        result = _cap(project_paths).new_document("write-up", name=name)
    finally:
        os.umask(previous_umask)
        for path in folders:
            path.chmod(0o755)
        output = project_paths.root / "write-up"
        if name is not None:
            output /= name
        # Restore search and write permission for teardown on the old tree.
        modes = {}
        for path in (*folders, *files):
            copied = output / path.relative_to(skeleton)
            if copied.exists():
                modes[path] = copied.stat().st_mode & 0o777
                copied.chmod(0o755 if path in folders else 0o644)

    assert project_paths.root / result["path"] == output
    assert modes == {**dict.fromkeys(folders, 0o750), **dict.fromkeys(files, 0o640)}
    for path in files:
        assert (output / path.relative_to(skeleton)).read_text() == "copied"


@pytest.mark.parametrize(("name", "tex"), [(None, "main.tex"), ("draft", "draft.tex")])
def test_the_bundled_skeleton_gives_sections_and_img_beside_the_document(
    project_paths: ProjectPaths, name: str | None, tex: str
) -> None:
    result = _cap(project_paths).new_document("write-up", name=name)

    folder = project_paths.root / result["path"]
    assert sorted(os.listdir(folder)) == sorted([tex, "img", "sections"])
    assert os.listdir(folder / "sections") == []
    assert os.listdir(folder / "img") == []


@pytest.mark.parametrize(("name", "tex"), [(None, "main.tex"), ("draft", "draft.tex")])
def test_a_skeletons_own_top_level_gitkeep_is_not_copied(
    project_paths: ProjectPaths, name: str | None, tex: str
) -> None:
    _seed_override_skeleton(project_paths)
    (project_paths.templates_dir / "paper-skeleton" / ".gitkeep").write_text("")

    result = _cap(project_paths).new_document("write-up", name=name)

    assert sorted(os.listdir(project_paths.root / result["path"])) == sorted(
        [tex, "img", "sections"]
    )


@pytest.mark.parametrize("name", [None, "draft"])
def test_new_document_without_a_skeleton_main_is_refused_and_writes_nothing(
    project_paths: ProjectPaths, monkeypatch: pytest.MonkeyPatch, name: str | None
) -> None:
    skeleton = project_paths.root.parent / "no-main"
    (skeleton / "sections").mkdir(parents=True)
    monkeypatch.setattr(LatexCapability, "_skeleton_root", lambda self: skeleton)
    before = _snapshot(project_paths.root.parent)

    with pytest.raises(NotFoundError) as refused:
        _cap(project_paths).new_document("fresh/place", name=name)

    assert str(refused.value) == "OpenPhysics paper skeleton is unavailable."
    assert _snapshot(project_paths.root.parent) == before


@needs_links
@pytest.mark.parametrize("name", [None, "draft"])
def test_new_document_refuses_the_project_root_reached_through_a_link(
    tmp_path: Path, name: str | None
) -> None:
    real = tmp_path / "real"
    real.mkdir()
    (real / ".git").mkdir()
    linked = tmp_path / "linked"
    linked.symlink_to(real, target_is_directory=True)
    cap = LatexCapability(ProjectPaths(linked), LatexConfig())
    before = _snapshot(tmp_path)

    with pytest.raises(ValidationError) as refused:
        cap.new_document(".", name=name)

    assert str(refused.value) == "'.' is the project root; a document needs a folder of its own."
    assert _snapshot(tmp_path) == before


@pytest.mark.parametrize("name", [None, "draft"])
@pytest.mark.parametrize("path", [".", "", "write-up/.."])
def test_new_document_refuses_the_project_root(
    project_paths: ProjectPaths, path: str, name: str | None
) -> None:
    _seed_override_skeleton(project_paths)
    before = _snapshot(project_paths.root.parent)

    with pytest.raises(ValidationError) as refused:
        _cap(project_paths).new_document(path, name=name)

    assert str(refused.value) == (
        f"{path!r} is the project root; a document needs a folder of its own."
    )
    assert _snapshot(project_paths.root.parent) == before


@needs_links
@pytest.mark.parametrize("name", [None, "draft"])
def test_new_document_refuses_a_link_out_of_the_root(
    project_paths: ProjectPaths, name: str | None
) -> None:
    _seed_override_skeleton(project_paths)
    outside = project_paths.root.parent / "outside"
    outside.mkdir()
    (project_paths.root / "out").symlink_to(outside, target_is_directory=True)
    before = _snapshot(project_paths.root.parent)

    with pytest.raises(ValidationError) as refused:
        _cap(project_paths).new_document("out", name=name)

    assert str(refused.value) == "path 'out' is outside the project root."
    assert _snapshot(project_paths.root.parent) == before


@needs_links
@pytest.mark.parametrize(
    ("name", "expected"),
    [
        (None, {"path": "drafts/wu", "main": "drafts/wu/main.tex"}),
        ("paper", {"path": "drafts/wu/paper", "main": "drafts/wu/paper/paper.tex"}),
    ],
)
def test_new_document_through_a_link_to_a_folder_inside_the_root_names_that_folder(
    project_paths: ProjectPaths, name: str | None, expected: dict[str, str]
) -> None:
    _seed_override_skeleton(project_paths)
    inside = project_paths.root / "drafts" / "wu"
    inside.mkdir(parents=True)
    (project_paths.root / "write-up").symlink_to(inside, target_is_directory=True)

    result = _cap(project_paths).new_document("write-up", name=name)

    assert {key: result[key] for key in ("path", "main")} == expected
    assert (project_paths.root / expected["main"]).is_file()
    assert (project_paths.root / "write-up").is_symlink()


def test_new_document_with_a_name_makes_a_folder_of_its_own(project_paths: ProjectPaths) -> None:
    _seed_override_skeleton(project_paths)
    cap = _cap(project_paths)

    result = cap.new_document("write-up", name="draft")

    folder = project_paths.root / "write-up" / "draft"
    assert result == {
        "path": "write-up/draft",
        "main": "write-up/draft/draft.tex",
        "bibliography": "../../literature/references",
    }
    assert sorted(os.listdir(folder)) == ["draft.tex", "img", "sections"]
    assert os.listdir(folder / "sections") == []
    assert os.listdir(project_paths.root / "write-up") == ["draft"]
    assert "\\bibliography{../../literature/references}" in (folder / "draft.tex").read_text()


def test_new_document_places_named_and_unnamed_documents_side_by_side(
    project_paths: ProjectPaths,
) -> None:
    _seed_override_skeleton(project_paths)
    cap = _cap(project_paths)
    write_up = project_paths.root / "write-up"

    cap.new_document("write-up", name="draft")
    (write_up / "draft" / "draft.tex").write_text("edited")
    cap.new_document("write-up", name="notes")
    cap.new_document("write-up")
    cap.new_document("write-up", name="talk")

    assert sorted(os.listdir(write_up)) == [
        "draft",
        "img",
        "main.tex",
        "notes",
        "sections",
        "talk",
    ]
    assert (write_up / "draft" / "draft.tex").read_text() == "edited"
    for name in ("notes", "talk"):
        assert sorted(os.listdir(write_up / name)) == sorted([f"{name}.tex", "img", "sections"])


def test_new_document_takes_a_name_of_64_characters(project_paths: ProjectPaths) -> None:
    _seed_override_skeleton(project_paths)
    name = "a" * 64
    result = _cap(project_paths).new_document("write-up", name=name)
    assert result["main"] == f"write-up/{name}/{name}.tex"


@pytest.mark.parametrize(
    "name",
    [
        "0",
        "9lives",
        "x-y",
        "x_y",
        "a_b-c",
        "Draft",
        "computation",
        "beacon",
        "com10",
        "LPT10",
        "conin",
        "nul0",
        "v1.2",
        "E=mc2",
        "a+b",
        "a,b",
        "2+2=4",
        "A.B",
        "a.tex",
        "a.b",
        "con2.x",
        "com10.x",
    ],
)
def test_a_name_inside_the_rule_is_taken(project_paths: ProjectPaths, name: str) -> None:
    _seed_override_skeleton(project_paths)

    result = _cap(project_paths).new_document("write-up", name=name)

    assert result["main"] == f"write-up/{name}/{name}.tex"
    assert (project_paths.root / result["main"]).is_file()


_NAME_RULE = (
    "must consist of letters, digits and the characters '_ + - . , =', start "
    "with a letter or a digit, not end in '.', and be at most 64 characters long."
)


@pytest.mark.parametrize(
    ("path", "name", "error", "message"),
    [
        ("write-up", "my draft", ValidationError, f"name 'my draft' {_NAME_RULE}"),
        ("write-up", "-draft", ValidationError, f"name '-draft' {_NAME_RULE}"),
        ("write-up", "_draft", ValidationError, f"name '_draft' {_NAME_RULE}"),
        ("write-up", "E=mc^2", ValidationError, f"name 'E=mc^2' {_NAME_RULE}"),
        ("write-up", "a b", ValidationError, f"name 'a b' {_NAME_RULE}"),
        ("write-up", "a.", ValidationError, f"name 'a.' {_NAME_RULE}"),
        ("write-up", ".a", ValidationError, f"name '.a' {_NAME_RULE}"),
        ("write-up", "+a", ValidationError, f"name '+a' {_NAME_RULE}"),
        ("write-up", "=a", ValidationError, f"name '=a' {_NAME_RULE}"),
        ("write-up", ",a", ValidationError, f"name ',a' {_NAME_RULE}"),
        ("write-up", "dräft", ValidationError, f"name 'dräft' {_NAME_RULE}"),
        ("write-up", "Ｄraft", ValidationError, f"name 'Ｄraft' {_NAME_RULE}"),
        ("write-up", "٣", ValidationError, f"name '٣' {_NAME_RULE}"),
        ("write-up", "Kelvin", ValidationError, f"name 'Kelvin' {_NAME_RULE}"),
        ("write-up", "ſraft", ValidationError, f"name 'ſraft' {_NAME_RULE}"),
        ("write-up", "İstanbul", ValidationError, f"name 'İstanbul' {_NAME_RULE}"),
        ("write-up", 7, ValidationError, f"name 7 {_NAME_RULE}"),
        ("write-up", "draft\n", ValidationError, f"name 'draft\\n' {_NAME_RULE}"),
        ("write-up", "a" * 65, ValidationError, f"name '{'a' * 65}' {_NAME_RULE}"),
        ("write-up", "", ValidationError, f"name '' {_NAME_RULE}"),
        ("fresh/place", "my draft", ValidationError, f"name 'my draft' {_NAME_RULE}"),
        (
            "write-up",
            "Sections",
            ValidationError,
            "name 'Sections' is an entry of the document skeleton.",
        ),
        (
            "fresh/place",
            "Sections",
            ValidationError,
            "name 'Sections' is an entry of the document skeleton.",
        ),
        (
            "write-up",
            "draft",
            ValidationError,
            "name 'draft' is an entry of the document skeleton.",
        ),
        (
            "write-up",
            "Draft",
            ValidationError,
            "name 'Draft' is an entry of the document skeleton.",
        ),
        ("write-up", "aux", ValidationError, "name 'aux' is a device name on Windows."),
        ("write-up", "COM0", ValidationError, "name 'COM0' is a device name on Windows."),
        ("fresh/place", "nul", ValidationError, "name 'nul' is a device name on Windows."),
        ("write-up", "aux.v2", ValidationError, "name 'aux.v2' is a device name on Windows."),
        ("write-up", "CON.tex", ValidationError, "name 'CON.tex' is a device name on Windows."),
        (
            "write-up",
            "nul.tar.gz",
            ValidationError,
            "name 'nul.tar.gz' is a device name on Windows.",
        ),
        (
            "write-up",
            "taken",
            ConflictError,
            "'write-up' already holds 'Taken'; a name has to differ from every "
            "entry there by more than its case.",
        ),
        (
            "a-file",
            "paper",
            ValidationError,
            "'a-file' runs through an entry that is not a folder.",
        ),
        (
            "a-file/below",
            "paper",
            ValidationError,
            "'a-file/below' runs through an entry that is not a folder.",
        ),
        ("../escape", "paper", ValidationError, "path '../escape' is outside the project root."),
    ],
    ids=[
        "a-bad-character",
        "a-leading-dash",
        "a-leading-underscore",
        "a-caret",
        "a-space",
        "a-trailing-dot",
        "a-leading-dot",
        "a-leading-plus",
        "a-leading-equals",
        "a-leading-comma",
        "a-non-ascii-letter",
        "a-full-width-letter",
        "a-digit-of-another-script",
        "a-kelvin-sign",
        "a-long-s",
        "a-dotted-capital-i",
        "a-name-that-is-no-string",
        "a-trailing-line-end",
        "65-characters",
        "an-empty-name",
        "a-bad-character-into-a-missing-path",
        "a-skeleton-folder",
        "a-skeleton-folder-into-a-missing-path",
        "a-skeleton-file-with-tex",
        "a-skeleton-file-with-tex-in-another-case",
        "aux",
        "COM0",
        "a-device-name-into-a-missing-path",
        "a-device-name-with-an-extension",
        "a-device-name-with-tex",
        "a-device-name-with-two-extensions",
        "an-entry-that-differs-by-case",
        "a-path-that-is-a-file",
        "a-path-under-a-file",
        "a-path-outside-the-root",
    ],
)
def test_new_document_refusals_write_nothing(
    project_paths: ProjectPaths,
    path: str,
    name: object,
    error: type[Exception],
    message: str,
) -> None:
    _seed_override_skeleton(project_paths)
    (project_paths.templates_dir / "paper-skeleton" / "draft.tex").write_text("skeleton")
    (project_paths.root / "write-up" / "Taken").mkdir(parents=True)
    (project_paths.root / "a-file").write_text("mine")
    before = _snapshot(project_paths.root.parent)

    with pytest.raises(error) as refused:
        _cap(project_paths).new_document(path, name=name)

    assert str(refused.value) == message
    assert _snapshot(project_paths.root.parent) == before


@pytest.mark.parametrize(
    "name",
    [
        "Con",
        "pRN",
        "aUx",
        "NuL",
        "Com0",
        "cOm1",
        "coM2",
        "COm3",
        "cOM4",
        "CoM5",
        "com6",
        "COM7",
        "Com8",
        "cOm9",
        "Lpt0",
        "lPt1",
        "lpT2",
        "LPt3",
        "lPT4",
        "LpT5",
        "lpt6",
        "LPT7",
        "Lpt8",
        "lPt9",
    ],
)
def test_new_document_refuses_every_windows_device_name_in_any_case(
    project_paths: ProjectPaths, name: str
) -> None:
    _seed_override_skeleton(project_paths)
    before = _snapshot(project_paths.root.parent)

    with pytest.raises(ValidationError) as refused:
        _cap(project_paths).new_document("fresh/place", name=name)

    assert str(refused.value) == f"name {name!r} is a device name on Windows."
    assert _snapshot(project_paths.root.parent) == before


def _add_an_unreadable_skeleton_file(paths: ProjectPaths) -> Path:
    """Give the skeleton's ``sections/`` a file that copies and one that will not.

    The second is readable until ``_unreadable_after_plan`` makes it otherwise, so a copy
    of the folder stops half way at the file system, whatever does the copying.
    """
    sections = paths.templates_dir / "paper-skeleton" / "sections"
    (sections / "a.tex").write_text("copied")
    (sections / "b.tex").write_text("unreadable")
    return sections / "b.tex"


@contextlib.contextmanager
def _unreadable_after_plan(path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Keep the rollback guards exercising a failure after successful preflight."""
    plan_document = LatexCapability._plan_document

    def plan_before_failure(cap, argument, name):
        plan = plan_document(cap, argument, name)
        path.chmod(0)
        return plan

    with monkeypatch.context() as patch:
        patch.setattr(LatexCapability, "_plan_document", plan_before_failure)
        try:
            yield
        finally:
            path.chmod(0o644)


@needs_unreadable
def test_a_named_copy_that_fails_half_way_leaves_nothing_it_made(
    project_paths: ProjectPaths, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed_override_skeleton(project_paths)
    unreadable = _add_an_unreadable_skeleton_file(project_paths)
    before = _snapshot(project_paths.root.parent)

    with _unreadable_after_plan(unreadable, monkeypatch), pytest.raises(OSError):
        _cap(project_paths).new_document("write-up/papers", name="draft")

    assert _snapshot(project_paths.root.parent) == before
    assert not os.path.lexists(project_paths.root / "write-up")
    result = _cap(project_paths).new_document("write-up/papers", name="draft")
    assert result["main"] == "write-up/papers/draft/draft.tex"


@needs_unreadable
def test_a_failure_after_a_read_only_skeleton_folder_can_be_retried(
    project_paths: ProjectPaths, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed_override_skeleton(project_paths)
    skeleton = project_paths.templates_dir / "paper-skeleton"
    sections = skeleton / "sections"
    (sections / "a.tex").write_text("copied")
    sections.chmod(0o555)
    last = skeleton / "z.tex"
    last.write_text("last")
    copied_sections = project_paths.root / "write-up" / "draft" / "sections"

    try:
        with _unreadable_after_plan(last, monkeypatch), pytest.raises(OSError):
            _cap(project_paths).new_document("write-up", name="draft")
        assert not (project_paths.root / "write-up").exists()
        assert _cap(project_paths).new_document("write-up", name="draft")["main"] == (
            "write-up/draft/draft.tex"
        )
    finally:
        sections.chmod(0o755)
        if copied_sections.exists():
            copied_sections.chmod(0o755)


@needs_unreadable
def test_a_named_copy_that_fails_half_way_leaves_an_existing_path(
    project_paths: ProjectPaths, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed_override_skeleton(project_paths)
    unreadable = _add_an_unreadable_skeleton_file(project_paths)
    (project_paths.root / "write-up").mkdir()

    with _unreadable_after_plan(unreadable, monkeypatch), pytest.raises(OSError):
        _cap(project_paths).new_document("write-up", name="draft")

    assert os.listdir(project_paths.root / "write-up") == []


@needs_unreadable
@pytest.mark.parametrize("holder", ["write-up", "write-up/papers"])
def test_a_named_copy_that_fails_leaves_a_folder_above_it_that_another_has_filled(
    project_paths: ProjectPaths, monkeypatch: pytest.MonkeyPatch, holder: str
) -> None:
    _seed_override_skeleton(project_paths)
    unreadable = _add_an_unreadable_skeleton_file(project_paths)
    real_plan = LatexCapability._plan_document

    def plan_then_race(self, path, name):
        plan = real_plan(self, path, name)
        (project_paths.root / holder).mkdir(parents=True)
        (project_paths.root / holder / "theirs.md").write_text("theirs")
        return plan

    monkeypatch.setattr(LatexCapability, "_plan_document", plan_then_race)

    with _unreadable_after_plan(unreadable, monkeypatch), pytest.raises(OSError):
        _cap(project_paths).new_document("write-up/papers", name="draft")

    assert os.listdir(project_paths.root / holder) == ["theirs.md"]
    assert (project_paths.root / holder / "theirs.md").read_text() == "theirs"


@needs_unreadable
def test_an_unnamed_copy_that_fails_half_way_is_completed_by_a_second_call(
    project_paths: ProjectPaths, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed_override_skeleton(project_paths)
    unreadable = _add_an_unreadable_skeleton_file(project_paths)
    folder = project_paths.root / "write-up"

    with _unreadable_after_plan(unreadable, monkeypatch), pytest.raises(OSError):
        _cap(project_paths).new_document("write-up")

    left = os.listdir(folder)
    assert "sections" not in left
    assert "main.tex" not in left
    skeleton = project_paths.templates_dir / "paper-skeleton"
    for entry in left:
        whole = {
            rel: kind
            for rel, kind in _snapshot(skeleton / entry).items()
            if Path(rel).name != ".gitkeep"
        }
        assert _snapshot(folder / entry) == whole
    result = _cap(project_paths).new_document("write-up")
    assert result["main"] == "write-up/main.tex"
    assert sorted(os.listdir(folder)) == ["img", "main.tex", "sections"]
    assert sorted(os.listdir(folder / "sections")) == ["a.tex", "b.tex"]


def test_a_top_level_file_whose_copy_fails_half_way_is_removed_and_a_second_call_writes_it(
    project_paths: ProjectPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed_override_skeleton(project_paths)
    macros = "\\newcommand{\\x}{}"
    (project_paths.templates_dir / "paper-skeleton" / "macros.tex").write_text(macros)
    folder = project_paths.root / "write-up"
    real_copyfileobj = latex_module.shutil.copyfileobj

    def copyfileobj(reader, writer, *args, **kwargs):
        if Path(writer.name).name == "macros.tex":
            writer.write(b"par")
            writer.flush()
            raise OSError(28, "No space left on device")
        return real_copyfileobj(reader, writer, *args, **kwargs)

    monkeypatch.setattr(latex_module.shutil, "copyfileobj", copyfileobj)

    with pytest.raises(OSError):
        _cap(project_paths).new_document("write-up")

    assert "macros.tex" not in os.listdir(folder)
    assert "main.tex" not in os.listdir(folder)
    monkeypatch.undo()
    _cap(project_paths).new_document("write-up")
    assert (folder / "macros.tex").read_text() == macros
    assert (folder / "main.tex").is_file()


class _WriterThatFailsHalfWay:
    """A text file whose first write lands five characters and then fails."""

    def __init__(self, handle) -> None:
        self._handle = handle

    def __enter__(self) -> "_WriterThatFailsHalfWay":
        return self

    def __exit__(self, *exc_info) -> None:
        self._handle.close()

    def write(self, text: str) -> int:
        self._handle.write(text[:5])
        self._handle.flush()
        raise OSError(28, "No space left on device")


def test_a_main_tex_whose_write_fails_half_way_is_removed_and_a_second_call_succeeds(
    project_paths: ProjectPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed_override_skeleton(project_paths)
    folder = project_paths.root / "write-up"
    real_open = open

    def open_failing_main(file, mode="r", *args, **kwargs):
        handle = real_open(file, mode, *args, **kwargs)
        if Path(file).name == "main.tex" and "x" in mode:
            return _WriterThatFailsHalfWay(handle)
        return handle

    monkeypatch.setattr(latex_module, "open", open_failing_main, raising=False)

    with pytest.raises(OSError):
        _cap(project_paths).new_document("write-up")

    assert not os.path.lexists(folder / "main.tex")
    monkeypatch.undo()
    result = _cap(project_paths).new_document("write-up")
    assert result["main"] == "write-up/main.tex"
    assert "\\bibliography{../literature/references}" in (folder / "main.tex").read_text()


@pytest.mark.parametrize("name", [None, "draft"])
def test_two_calls_at_once_give_one_document_and_one_refusal(
    project_paths: ProjectPaths, monkeypatch: pytest.MonkeyPatch, name: str | None
) -> None:
    """Both calls decide before either writes; the second to create an entry
    meets the refusal, not an error of the file system."""
    _seed_override_skeleton(project_paths)
    cap = _cap(project_paths)
    decided = threading.Barrier(2, timeout=10)
    real_plan = LatexCapability._plan_document

    def plan_then_wait(self, path, name):
        plan = real_plan(self, path, name)
        decided.wait()
        return plan

    monkeypatch.setattr(LatexCapability, "_plan_document", plan_then_wait)
    outcomes: list[object] = []

    def call() -> None:
        try:
            outcomes.append(cap.new_document("write-up", name=name))
        except Exception as exc:  # noqa: BLE001 - the outcome is the assertion
            outcomes.append(exc)

    threads = [threading.Thread(target=call) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)

    documents = [outcome for outcome in outcomes if isinstance(outcome, dict)]
    refusals = [outcome for outcome in outcomes if isinstance(outcome, ConflictError)]
    assert len(documents) == 1 and len(refusals) == 1, outcomes
    if name is None:
        assert str(refusals[0]) == "Refusing to overwrite existing 'write-up/main.tex'."
    else:
        assert str(refusals[0]) == (
            "'write-up' already holds 'draft'; a name has to differ from every "
            "entry there by more than its case."
        )


def test_compile_of_a_named_document_clears_its_own_aux_files(
    monkeypatch: pytest.MonkeyPatch, project_paths: ProjectPaths
) -> None:
    cap = LatexCapability(project_paths, LatexConfig(enabled=True, engine="pdflatex"))
    cap.new_document("write-up")
    cap.new_document("write-up", name="draft")
    cap.new_document("write-up", name="notes")
    write_up = project_paths.root / "write-up"
    for sibling in (write_up / "main.aux", write_up / "notes" / "notes.aux"):
        sibling.write_text("\\relax\n")

    def write(cmd, workdir):
        (workdir / "draft.log").write_text("Output written on draft.pdf (1 page).")
        (workdir / "draft.aux").write_text("\\relax\n")
        (workdir / "draft.pdf").write_bytes(b"%PDF-1.5")

    calls = _fake_engine(monkeypatch, write)
    result = cap.compile("write-up/draft/draft.tex")

    assert result["ok"] is True
    assert calls[0][-1] == "draft.tex"
    assert not (write_up / "draft" / "draft.aux").exists()
    assert (write_up / "main.aux").is_file()
    assert (write_up / "notes" / "notes.aux").is_file()


@needs_links
def test_new_document_wires_the_bibliography_under_a_root_reached_through_a_link(
    tmp_path: Path,
) -> None:
    real = tmp_path / "real"
    real.mkdir()
    (real / ".git").mkdir()
    linked = tmp_path / "linked"
    linked.symlink_to(real, target_is_directory=True)
    cap = LatexCapability(ProjectPaths(linked), LatexConfig())

    assert cap.new_document("write-up")["bibliography"] == "../literature/references"
    assert cap.new_document("write-up", name="draft")["bibliography"] == (
        "../../literature/references"
    )
