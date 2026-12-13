"""find_project_root anchors the workspace; ensure_dirs provisions the on-disk
layout ProjectPaths names."""

import json
import os
from pathlib import Path

import pytest

from openphysics.authoring_mode import MARKER_KIND, marker_path
from openphysics.project import ProjectPaths, find_project_root


def _mark(root: Path, name: str) -> Path:
    (root / name).mkdir(parents=True, exist_ok=True)
    return root


def _mark_authoring(root: Path, kind: str = MARKER_KIND) -> Path:
    path = marker_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"kind": kind, "version": 1}), encoding="utf-8")
    return root


def test_ensure_dirs_provisions_main_agent_dir(project_paths):
    project_paths.ensure_dirs()
    assert project_paths.main_agent_dir.is_dir()
    assert project_paths.main_agent_dir == project_paths.openphysics_dir / "main_agent"


@pytest.mark.skipif(os.name != "posix", reason="POSIX directory search permissions")
def test_project_exists_with_an_unsearchable_openphysics_directory(tmp_path):
    paths = ProjectPaths(tmp_path)
    paths.openphysics_dir.mkdir()
    paths.db_path.touch()
    paths.config_path.touch()
    assert paths.exists()

    paths.openphysics_dir.chmod(0)
    try:
        if os.access(paths.openphysics_dir, os.X_OK):
            pytest.skip("directory search permission is not enforced")
        assert not paths.exists()
    finally:
        paths.openphysics_dir.chmod(0o755)
    assert paths.exists()


@pytest.mark.skipif(os.name != "posix", reason="POSIX directory search permissions")
def test_unsearchable_authoring_marker_directory_leaves_project_lookup_available(tmp_path):
    paths = ProjectPaths(tmp_path)
    paths.openphysics_dir.mkdir()
    paths.db_path.touch()
    paths.config_path.touch()
    marker_dir = marker_path(tmp_path).parent
    marker_dir.mkdir()
    marker_dir.chmod(0)
    try:
        if os.access(marker_dir, os.X_OK):
            pytest.skip("directory search permission is not enforced")
        assert paths.exists()
    finally:
        marker_dir.chmod(0o755)


def test_openphysics_marker_beats_an_outer_git_repo(tmp_path):
    outer = _mark(tmp_path / "outer", ".git")
    project = _mark(outer / "proj", ".openphysics")

    assert find_project_root(project) == project.resolve()


def test_nested_project_resolves_from_a_subdirectory(tmp_path):
    outer = _mark(tmp_path / "outer", ".git")
    project = _mark(outer / "proj", ".openphysics")
    deep = project / "notes" / "drafts"
    deep.mkdir(parents=True)

    assert find_project_root(deep) == project.resolve()


def test_nearest_openphysics_wins_over_a_closer_git_dir(tmp_path):
    project = _mark(tmp_path / "outer", ".openphysics")
    inner = _mark(project / "vendored", ".git")

    assert find_project_root(inner) == project.resolve()


def test_authoring_marker_beats_an_outer_git_repo(tmp_path):
    """An authoring root carries no ``.openphysics/`` by design, so the marker
    dir is the only thing that stops the walk before the enclosing repo — the
    install repo checked out inside a wider workspace is exactly that shape."""
    outer = _mark(tmp_path / "outer", ".git")
    root = _mark_authoring(outer / "public")
    deep = root / "src" / "openphysics"
    deep.mkdir(parents=True)

    assert find_project_root(deep) == root.resolve()


def test_nearest_marker_wins_when_both_idioms_stack(tmp_path):
    """Either marker anchors, so the nearest one wins: a project inside an
    authoring root resolves to the project."""
    authoring = _mark_authoring(tmp_path / "install")
    project = _mark(authoring / "fixtures" / "proj", ".openphysics")

    assert find_project_root(project) == project.resolve()
    assert find_project_root(authoring) == authoring.resolve()


def test_a_foreign_marker_file_does_not_anchor(tmp_path):
    """The walk applies the same validity test ProjectPaths.authoring_mode does,
    so a marker of another kind leaves the git fallback in charge."""
    repo = _mark(tmp_path / "repo", ".git")
    _mark_authoring(repo / "vendor", kind="something-else")
    deep = repo / "vendor" / "src"
    deep.mkdir(parents=True)

    assert find_project_root(deep) == repo.resolve()


def test_git_root_still_anchors_a_project_with_no_marker(tmp_path):
    repo = _mark(tmp_path / "repo", ".git")
    deep = repo / "src" / "pkg"
    deep.mkdir(parents=True)

    assert find_project_root(deep) == repo.resolve()

