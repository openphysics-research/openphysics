r"""Every TeX engine OpenPhysics spawns runs sandboxed and non-interactively.

OpenPhysics runs a TeX engine over source it did not write: a paper fetched from
arXiv, compiled by the equation probes to read its printed numbers, and a
project's own `.tex` compiled by `compile_latex`. Without ``-no-shell-escape`` a
`\write18` in any of them executes arbitrary shell commands at compile time.

Three engine invocations exist — the LaTeX equation probe, the plain-TeX
equation probe, and `compile_latex` — and the gate is asserted at each. The
plain-TeX probe additionally runs pdftex, a *different binary* reached by a
different resolution path, so it gets the flag on its own account rather than by
inheriting the LaTeX probe's.

Non-interactivity is the corollary and is enforced twice over: the engine is
told not to stop for input, and its stdin is closed outright. A capability tool
runs inside a stdio MCP server whose stdin is the live JSON-RPC pipe, so a TeX
child that inherited stdin could read the protocol stream — and a prompt would
hang the daemon rather than fail it.
"""

from __future__ import annotations

import hashlib
import subprocess
from pathlib import Path

import pytest

from openphysics.capabilities.latex import LatexCapability, LatexConfig
from openphysics.capabilities.latex import version as latex_version
from openphysics.capabilities.literature import latex as literature_latex
from openphysics.capabilities.literature import plain_tex_probe
from openphysics.project import ProjectPaths


def _spy(recorded: list[dict]):
    def run(cmd, **kwargs):
        recorded.append({"cmd": list(cmd), **kwargs})
        workdir = Path(kwargs.get("cwd", "."))
        for name in ("main.log", "paper.log", "draft.log"):
            (workdir / name).write_text("Output written on x.pdf (1 page).")
        return subprocess.CompletedProcess(cmd, 0, b"", b"")

    return run


# --- the LaTeX equation probe -------------------------------------------------


def test_build_command_includes_no_shell_escape() -> None:
    """The flag must be present in the build subprocess command list."""
    source = Path(literature_latex.__file__).read_text(encoding="utf-8")
    # The flag appears as a positional arg in the ``cmd = [...]`` block.
    assert '"-no-shell-escape"' in source, (
        "Literature-side LaTeX engine invocation must pass -no-shell-escape (S12)."
    )


def test_build_command_runs_non_interactively() -> None:
    """Corollary: the engine must run non-interactively so a
    malformed paper source cannot pause the daemon waiting for stdin.
    ``-interaction=nonstopmode`` is the v0.1 non-interactive mode
    (``concerns-coverage-matrix.md`` + ``testing-strategy.md``
    §`security/sandbox/`).
    """
    source = Path(literature_latex.__file__).read_text(encoding="utf-8")
    assert '"-interaction=nonstopmode"' in source, (
        "Literature-side LaTeX engine invocation must run non-interactively "
        "via -interaction=nonstopmode (S12)."
    )


def test_the_latex_probe_child_never_inherits_stdin(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    recorded: list[dict] = []
    monkeypatch.setattr(literature_latex.subprocess, "run", _spy(recorded))
    source = tmp_path / "source"
    source.mkdir()
    (source / "main.tex").write_text(
        "\\documentclass{article}\\begin{document}x\\end{document}"
    )
    literature_latex._build(source, "main.tex", ["/usr/bin/pdflatex"])
    assert recorded, "the probe did not spawn an engine"
    for call in recorded:
        assert call["stdin"] is subprocess.DEVNULL
        assert "-no-shell-escape" in call["cmd"]
        assert "-interaction=nonstopmode" in call["cmd"]


# --- the plain-TeX equation probe ---------------------------------------------


def test_the_plain_tex_probe_gates_its_own_pdftex_invocation(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """pdftex is a different binary reached by a different resolution path, so
    it carries the flags on its own account."""
    recorded: list[dict] = []
    monkeypatch.setattr(plain_tex_probe.subprocess, "run", _spy(recorded))
    source = tmp_path / "source"
    source.mkdir()
    (source / "main.tex").write_text("\\magnification=1200\n$$a=b\\eqno(1)$$\n\\bye\n")
    with pytest.raises(plain_tex_probe.ProbeFailed):
        # The spy writes no eqmap, so the probe reports capturing nothing —
        # after having spawned the child this test is about.
        plain_tex_probe.probe_equation_sites(source, "main.tex", "/usr/bin/pdftex")
    assert recorded, "the plain-TeX probe did not spawn an engine"
    for call in recorded:
        assert call["cmd"][0] == "/usr/bin/pdftex"
        assert "-no-shell-escape" in call["cmd"]
        assert "-interaction=nonstopmode" in call["cmd"]
        assert call["stdin"] is subprocess.DEVNULL


def test_the_plain_tex_probe_bounds_its_compile(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A source that loops must not hold the daemon indefinitely."""
    recorded: list[dict] = []
    monkeypatch.setattr(plain_tex_probe.subprocess, "run", _spy(recorded))
    source = tmp_path / "source"
    source.mkdir()
    (source / "main.tex").write_text("\\magnification=1200\n\\bye\n")
    with pytest.raises(plain_tex_probe.ProbeFailed):
        plain_tex_probe.probe_equation_sites(source, "main.tex", "/usr/bin/pdftex")
    assert all(call["timeout"] == plain_tex_probe.PROBE_TIMEOUT for call in recorded)


def test_the_probe_never_writes_into_the_papers_own_source_tree(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The wrapper is generated into a copy. A paper's downloaded source is
    evidence: the indexer reads it and leaves it exactly as fetched."""
    recorded: list[dict] = []
    monkeypatch.setattr(plain_tex_probe.subprocess, "run", _spy(recorded))
    source = tmp_path / "source"
    source.mkdir()
    (source / "main.tex").write_text("\\magnification=1200\n\\bye\n")
    before = {p.name for p in source.iterdir()}
    with pytest.raises(plain_tex_probe.ProbeFailed):
        plain_tex_probe.probe_equation_sites(source, "main.tex", "/usr/bin/pdftex")
    assert {p.name for p in source.iterdir()} == before
    assert Path(recorded[0]["cwd"]) != source


# --- compile_latex ------------------------------------------------------------


def test_compile_latex_gates_both_engines(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The MCP compile surface runs a LaTeX engine or pdftex depending on the
    source's format. Both are spawned from here, so both are gated here."""
    from openphysics.store import ensure_project

    ensure_project(tmp_path)
    paths = ProjectPaths(tmp_path)
    recorded: list[dict] = []
    monkeypatch.setattr(latex_version.subprocess, "run", _spy(recorded))
    monkeypatch.setattr(
        latex_version, "find_executable", lambda name, **k: f"/usr/bin/{name}"
    )
    monkeypatch.setattr(
        LatexCapability, "resolve_plain_tex_engine", lambda self: "/usr/bin/pdftex"
    )
    cap = LatexCapability(paths, LatexConfig(enabled=True))

    (tmp_path / "draft.tex").write_text(
        "\\documentclass{article}\\begin{document}x\\end{document}"
    )
    cap.compile("draft.tex")
    (tmp_path / "paper.tex").write_text("\\magnification=1200\n$$a=b\\eqno(1)$$\n\\bye\n")
    cap.compile("paper.tex")

    engines = {call["cmd"][0] for call in recorded}
    assert "/usr/bin/pdflatex" in engines and "/usr/bin/pdftex" in engines
    for call in recorded:
        if call["cmd"][0].endswith("bibtex"):
            continue
        assert "-no-shell-escape" in call["cmd"], call["cmd"]
        assert "-interaction=nonstopmode" in call["cmd"], call["cmd"]
        assert call["stdin"] is subprocess.DEVNULL


def test_compile_latex_removes_the_generated_prelude(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The plain-TeX prelude is generated into the user's own paper directory.
    It is not theirs, so it does not outlive the call."""
    from openphysics.store import ensure_project

    ensure_project(tmp_path)
    paths = ProjectPaths(tmp_path)
    monkeypatch.setattr(latex_version.subprocess, "run", _spy([]))
    monkeypatch.setattr(
        LatexCapability, "resolve_plain_tex_engine", lambda self: "/usr/bin/pdftex"
    )
    (tmp_path / "paper.tex").write_text("\\input harvmac\n\\eqn\\aa{a=b}\n\\bye\n")
    LatexCapability(paths, LatexConfig(enabled=True)).compile("paper.tex")
    assert not list(tmp_path.glob("openphysics-plain-prelude*"))


def test_compile_latex_will_not_clobber_a_file_under_the_prelude_name(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The prelude is generated into the user's own directory and deleted after.
    A pre-existing file under that name is theirs; the compile goes without the
    prelude rather than destroying it."""
    from openphysics.store import ensure_project

    ensure_project(tmp_path)
    paths = ProjectPaths(tmp_path)
    monkeypatch.setattr(latex_version.subprocess, "run", _spy([]))
    monkeypatch.setattr(
        LatexCapability, "resolve_plain_tex_engine", lambda self: "/usr/bin/pdftex"
    )
    key = hashlib.sha256(b"paper.pdf").hexdigest()
    theirs = tmp_path / f"openphysics-plain-prelude-{key}.tex"
    theirs.write_text("% a file that happens to share the name\n")
    (tmp_path / "paper.tex").write_text("\\input harvmac\n\\eqn\\aa{a=b}\n\\bye\n")

    LatexCapability(paths, LatexConfig(enabled=True)).compile("paper.tex")

    assert theirs.read_text() == "% a file that happens to share the name\n"
