"""Single-layer built-in resource roots, and the environment-derived provenance.

The roots are package data, so resolution is one join. Provenance is the
separate, load-bearing signal: the extension refuses to activate an installed
backend reporting anything but ``"package"``, and scaffolding refuses to write
into a ``"package"`` tree — so both arms need coverage.
"""

from __future__ import annotations

import json
from pathlib import Path

from openphysics.authoring_mode import MARKER_DIR_NAME, MARKER_FILENAME, MARKER_KIND
from openphysics.skills.roots import (
    builtin_root,
    provenance_for,
    schemas_root,
    skill_source_root,
)


def _checkout_shaped_pkg(tmp_path: Path, *, marker: bool = True) -> Path:
    """``<root>/src/openphysics`` with the authoring marker at ``<root>``."""
    pkg = tmp_path / "src" / "openphysics"
    pkg.mkdir(parents=True)
    if marker:
        marker_dir = tmp_path / MARKER_DIR_NAME
        marker_dir.mkdir()
        (marker_dir / MARKER_FILENAME).write_text(
            json.dumps({"kind": MARKER_KIND, "marker_version": 1}), encoding="utf-8"
        )
    return pkg


def test_root_is_a_single_join_under_the_package(tmp_path: Path) -> None:
    pkg = _checkout_shaped_pkg(tmp_path)
    root, _ = builtin_root("skill-source", package_root=pkg)
    assert root == pkg / "skill-source"


def test_root_is_reported_even_when_absent(tmp_path: Path) -> None:
    """Callers treat a missing root as an empty tree; the join is unconditional."""
    pkg = _checkout_shaped_pkg(tmp_path)
    root, _ = builtin_root("skill-source", package_root=pkg)
    assert not root.exists()
    assert root == pkg / "skill-source"


def test_authoring_marker_above_the_package_means_checkout(tmp_path: Path) -> None:
    pkg = _checkout_shaped_pkg(tmp_path)
    assert provenance_for(pkg) == "checkout"
    assert builtin_root("skill-source", package_root=pkg)[1] == "checkout"


def test_no_marker_means_package(tmp_path: Path) -> None:
    """The installed-wheel shape: ``<venv>/lib/pythonX.Y/site-packages/openphysics``,
    whose grandparent is the interpreter library directory and carries no marker."""
    pkg = tmp_path / "lib" / "python3.12" / "site-packages" / "openphysics"
    pkg.mkdir(parents=True)
    assert provenance_for(pkg) == "package"
    assert builtin_root("skill-source", package_root=pkg)[1] == "package"


def test_a_checkout_shaped_tree_without_the_marker_is_package(tmp_path: Path) -> None:
    """Shape alone does not make a checkout — the marker is the signal."""
    pkg = _checkout_shaped_pkg(tmp_path, marker=False)
    assert provenance_for(pkg) == "package"


def test_a_malformed_marker_does_not_claim_checkout(tmp_path: Path) -> None:
    pkg = _checkout_shaped_pkg(tmp_path, marker=False)
    marker_dir = tmp_path / MARKER_DIR_NAME
    marker_dir.mkdir()
    (marker_dir / MARKER_FILENAME).write_text("{not json", encoding="utf-8")
    assert provenance_for(pkg) == "package"


def test_this_repo_resolves_the_authored_trees() -> None:
    skill_root, provenance = builtin_root("skill-source")
    assert provenance == "checkout"
    assert skill_root.is_dir()
    assert skill_source_root() == skill_root
    schema_root = schemas_root()
    assert schema_root == skill_root / "schemas"
    assert schema_root.is_dir()
