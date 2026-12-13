"""A fresh git clone behaves identically to this checkout at install.

Clones this repository's committed state into a scratch dir, provisions it
the documented headless way (``uv sync --frozen``), and initializes a project
from each install. The two projects must agree on the scaffolded layout and
on the composed adapter outputs byte-for-byte — regressions here mean the
clone path (what users actually get) has drifted from the tree developers
test against, e.g. an uncommitted-but-load-bearing file.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest


#: The directory holding `pyproject.toml` — the package root a user clones and
#: syncs. It is the git toplevel in a public clone and `public/` in the dev
#: repo, so the clone is taken from the toplevel and the sync runs at the same
#: relative position inside it.
PKG_DIR = Path(__file__).resolve().parents[4]


def _git_toplevel() -> Path:
    return Path(
        subprocess.run(
            ["git", "rev-parse", "--show-toplevel"],
            cwd=PKG_DIR,
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
    )


def _relative_files(root: Path) -> set[str]:
    return {str(p.relative_to(root)) for p in root.rglob("*") if p.is_file()}


@pytest.fixture(scope="module")
def cloned_cli(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """The openphysics CLI of a freshly cloned + uv-synced copy of this repo."""
    if shutil.which("git") is None or shutil.which("uv") is None:
        pytest.skip("git and uv are required for the clone-parity suite")
    top = _git_toplevel()
    rel = PKG_DIR.relative_to(top)
    clone_dir = tmp_path_factory.mktemp("clone") / "openphysics"
    subprocess.run(
        ["git", "clone", "--quiet", str(top), str(clone_dir)],
        check=True,
        capture_output=True,
        text=True,
        timeout=300,
    )
    pkg_clone = clone_dir / rel
    sync = subprocess.run(
        ["uv", "sync", "--frozen"],
        cwd=pkg_clone,
        capture_output=True,
        text=True,
        timeout=600,
    )
    assert sync.returncode == 0, f"uv sync --frozen failed in the clone: {sync.stderr[-1000:]}"
    cli = pkg_clone / ".venv" / "bin" / "openphysics"
    assert cli.exists(), "clone's venv did not produce the openphysics entry point"
    return cli


def test_clone_init_matches_checkout_init(
    tmp_path: Path, run_openphysics, cloned_cli: Path
) -> None:
    checkout_project = tmp_path / "from-checkout"
    clone_project = tmp_path / "from-clone"
    checkout_project.mkdir()
    clone_project.mkdir()

    result = run_openphysics("init", str(checkout_project))
    assert result.returncode == 0, result.stderr
    result = run_openphysics("init", str(clone_project), cli=cloned_cli)
    assert result.returncode == 0, result.stderr

    # Identical scaffolded surface (names) for the harness-facing trees.
    for relative in (
        ".openphysics/generated",
        ".openphysics/agents",
        ".claude",
    ):
        checkout_tree = checkout_project / relative
        clone_tree = clone_project / relative
        assert _relative_files(checkout_tree) == _relative_files(clone_tree), (
            f"clone and checkout scaffold different file sets under {relative}"
        )

    # Composed adapter outputs are byte-identical: same skill-source, same
    # composer, same rendered text (interpreter-specific files like .mcp.json
    # legitimately differ and are excluded).
    generated = ".openphysics/generated"
    for relative in sorted(_relative_files(checkout_project / generated)):
        checkout_bytes = (checkout_project / generated / relative).read_bytes()
        clone_bytes = (clone_project / generated / relative).read_bytes()
        assert checkout_bytes == clone_bytes, (
            f"generated output differs between clone and checkout: {generated}/{relative}"
        )

    # Root guidance parity, including the USER RULES region.
    assert (checkout_project / "CLAUDE.md").read_bytes() == (
        clone_project / "CLAUDE.md"
    ).read_bytes()
