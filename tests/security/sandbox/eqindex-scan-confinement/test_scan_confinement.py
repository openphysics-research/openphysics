r"""The source scan reads only the paper, and runs nothing.

The scanner walks an untrusted source tree following its `\input` chain, so the
tree gets to name the files it is read from. Two containment properties hold
whatever it names:

- **Confinement.** A target resolving outside the paper's own `source/` tree is
  skipped, exactly as a macro package (`\input harvmac`) is — never opened. The
  same posture `_parse_aux_labels` takes on the aux side-channel.
- **No subprocess.** The scan path is pure text processing. Its whole value is
  indexing a paper on a host that cannot compile it, so spawning anything would
  reintroduce the dependency it exists to remove — and would hand an untrusted
  source a process to influence.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from openphysics.capabilities.literature.plain_tex import scan_equation_sites


FIXTURES = Path(__file__).resolve().parents[3] / "fixtures" / "papers"


def test_escaping_input_targets_are_never_read(tmp_path: Path) -> None:
    """The committed fixture, staged with a real file waiting outside the tree.

    Its main file `\\input`s a relative parent path, an absolute system path, and
    a macro package. Only the sibling that is genuinely inside the tree is read.
    """
    import shutil

    root = tmp_path / "literature" / "Paper"
    root.mkdir(parents=True)
    shutil.copytree(FIXTURES / "plain-input-escape" / "source", root / "source")
    # Bait: a readable file at the relative target the source tries to reach.
    (root / "outside.tex").write_text("$$ leaked \\eqno(7.7) $$\n", encoding="utf-8")

    sites = scan_equation_sites(root / "source", "main.tex")

    assert [(s.number, s.file) for s in sites] == [
        ("1", "main.tex"),
        ("2", "inside.tex"),
        ("3", "main.tex"),
    ]
    assert "7.7" not in [s.number for s in sites]


def test_a_symlink_out_of_the_tree_is_not_followed(tmp_path: Path) -> None:
    """Targets are resolved before the containment check, so a symlink pointing
    out of the tree is caught by the same rule a `..` path is."""
    outside = tmp_path / "outside.tex"
    outside.write_text("$$ leaked \\eqno(7.7) $$\n", encoding="utf-8")
    source = tmp_path / "source"
    source.mkdir()
    (source / "main.tex").write_text(
        "\\magnification=1200\n\\input escape\n$$ a \\eqno(1) $$\n", encoding="utf-8"
    )
    try:
        (source / "escape.tex").symlink_to(outside)
    except OSError:  # pragma: no cover - platforms without symlink permission
        pytest.skip("symlinks are not available on this host")

    assert [s.number for s in scan_equation_sites(source, "main.tex")] == ["1"]


def test_a_symlinked_main_file_scans_under_its_tree_relative_name(
    tmp_path: Path,
) -> None:
    """A `main_tex` that is itself a symlink out of the tree still scans.

    The name a record carries is the one the paper's own chain names, carried
    down the walk rather than derived from the resolved path — which for a
    symlinked file points outside the tree entirely. Deriving it raised, taking
    down the scan of a paper whose *content* was never in question. Confinement
    is enforced where `\\input` targets are resolved, which is the decision
    point that governs what gets read; it is not re-derived from a filename.
    """
    real = tmp_path / "real"
    real.mkdir()
    (real / "main.tex").write_text(
        "\\magnification=1200\n$$ a \\eqno(1) $$\n", encoding="utf-8"
    )

    source = tmp_path / "source"
    source.mkdir()
    try:
        (source / "main.tex").symlink_to(real / "main.tex")
    except OSError:  # pragma: no cover - platforms without symlink permission
        pytest.skip("symlinks are not available on this host")

    sites = scan_equation_sites(source, "main.tex")

    assert [(s.number, s.file) for s in sites] == [("1", "main.tex")]


def test_an_absolute_target_is_refused(tmp_path: Path) -> None:
    source = tmp_path / "source"
    source.mkdir()
    (source / "main.tex").write_text(
        "\\magnification=1200\n\\input /etc/passwd\n\\input{/etc/hosts}\n"
        "$$ a \\eqno(1) $$\n",
        encoding="utf-8",
    )

    assert [s.number for s in scan_equation_sites(source, "main.tex")] == ["1"]


def test_the_scan_path_spawns_no_subprocess(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A sentinel over the whole scan: any process spawn fails the test.

    Indexing without a TeX install is the scanner's entire reason to exist, so a
    spawn here would be both a lost capability and a surface an untrusted source
    could reach.
    """
    import shutil

    def _forbidden(*args, **kwargs):  # type: ignore[no-untyped-def]
        raise AssertionError(f"the scan path spawned a subprocess: {args!r}")

    for name in ("run", "Popen", "call", "check_call", "check_output"):
        monkeypatch.setattr(subprocess, name, _forbidden)

    root = tmp_path / "paper"
    shutil.copytree(FIXTURES / "harvmac-basic" / "source", root / "source")

    sites = scan_equation_sites(root / "source", "main.tex")

    assert len(sites) == 9


def test_the_gate_path_spawns_no_subprocess(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The PDF side too: pdfminer.six is a pure-Python parser, so verifying an
    index touches no external binary either."""
    import shutil

    from openphysics.capabilities.literature.plain_tex import verify_and_build

    def _forbidden(*args, **kwargs):  # type: ignore[no-untyped-def]
        raise AssertionError(f"the gate path spawned a subprocess: {args!r}")

    for name in ("run", "Popen", "call", "check_call", "check_output"):
        monkeypatch.setattr(subprocess, name, _forbidden)

    root = tmp_path / "paper"
    shutil.copytree(FIXTURES / "plain-literal" / "source", root / "source")
    shutil.copy(FIXTURES / "plain-literal" / "paper.pdf", root / "paper.pdf")

    sites = list(scan_equation_sites(root / "source", "main.tex"))
    result = verify_and_build(sites, root / "paper.pdf", paper_key="Smith:2026abc")

    assert result.verified is True
