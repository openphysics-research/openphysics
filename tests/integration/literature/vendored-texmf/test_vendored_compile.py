"""A paper compiles against the TeX tree OpenPhysics ships, and yields to the user's.

`jheppub.sty` alone blocked 13 of 34 papers in the field report this tree
answers. Shipping it is only half the mechanism; the other half is that it never
displaces a copy the user already has, which is a property of how `TEXINPUTS` is
built and is asserted here against a real engine rather than inferred.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from openphysics.capabilities.tex_inputs import texinputs_value, vendored_texmf_root


pdflatex = shutil.which("pdflatex")
requires_pdflatex = pytest.mark.skipif(pdflatex is None, reason="no local pdflatex")

FIXTURE = (
    Path(__file__).resolve().parents[4]
    / "tests"
    / "fixtures"
    / "papers"
    / "latex-jheppub-compile"
    / "source"
)


def _compile(workdir: Path, texinputs: str, home: Path) -> subprocess.CompletedProcess:
    # A bare environment, so the result depends on TEXINPUTS and nothing the
    # developer happens to have in their own shell.
    env = {"PATH": os.environ.get("PATH", "/usr/bin"), "HOME": str(home), "TEXINPUTS": texinputs}
    return subprocess.run(
        [
            pdflatex,
            "-no-shell-escape",
            "-interaction=nonstopmode",
            "-draftmode",
            "main.tex",
        ],
        cwd=workdir,
        env=env,
        capture_output=True,
        stdin=subprocess.DEVNULL,
        timeout=180,
        check=False,
    )


def _stage(tmp_path: Path) -> tuple[Path, Path]:
    workdir = tmp_path / "work"
    shutil.copytree(FIXTURE, workdir)
    home = tmp_path / "home"
    (home / "texmf" / "tex" / "latex").mkdir(parents=True)
    return workdir, home


@requires_pdflatex
def test_a_paper_needing_jheppub_fails_without_the_vendored_tree(
    tmp_path: Path,
) -> None:
    """The premise. Without the shipped copy — and with the developer's own
    ``~/texmf`` out of the picture — this fixture cannot compile at all."""
    workdir, home = _stage(tmp_path)
    result = _compile(workdir, f"{workdir}{os.pathsep}{os.pathsep}", home)
    log = (workdir / "main.log").read_text(encoding="utf-8", errors="replace")
    assert result.returncode != 0
    assert "jheppub.sty' not found" in log


@requires_pdflatex
def test_the_vendored_tree_is_what_makes_it_compile(tmp_path: Path) -> None:
    workdir, home = _stage(tmp_path)
    result = _compile(workdir, texinputs_value(workdir), home)
    assert result.returncode == 0, (workdir / "main.log").read_text(errors="replace")[-2000:]


@requires_pdflatex
def test_a_users_own_copy_wins_over_the_vendored_one(tmp_path: Path) -> None:
    """The normative half of the TEXINPUTS order. kpathsea expands the empty
    element into the user's whole default tree; because that marker precedes the
    vendored entry, a copy in TEXMFHOME is the one that resolves. Written the
    other way round, OpenPhysics would silently override a package the user
    installed deliberately — perhaps a newer one, perhaps a patched one."""
    workdir, home = _stage(tmp_path)
    marker = "OPENPHYSICS-USER-COPY"
    shipped = vendored_texmf_root() / "tex" / "latex" / "jheppub.sty"
    assert shipped.is_file()
    user_copy = home / "texmf" / "tex" / "latex" / "jheppub.sty"
    user_copy.write_text(
        shipped.read_text(encoding="utf-8") + f"\n\\message{{{marker}}}\n",
        encoding="utf-8",
    )
    result = _compile(workdir, texinputs_value(workdir), home)
    log = (workdir / "main.log").read_text(encoding="utf-8", errors="replace")
    assert result.returncode == 0, log[-2000:]
    assert marker in log, "the vendored copy shadowed the user's own"
