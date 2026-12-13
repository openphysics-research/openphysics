"""The build script's archive step, exercised against real directories.

``tools/build.sh`` clears its output directory twice per build. Everything the
previous build produced is rescued into ``dist/archive/<version>/<key>/``
first, so a released wheel, sdist, or ``.vsix`` survives every later build —
the step exists because it once did not, and a release's only copy was
destroyed by the next build.

The step's functions are extracted from the script and driven directly. That
keeps the test cheap enough to run in the ordinary suite while still exercising
the shipped code: the text under test is the script's own, and a rename or a
rewrite that drops either function fails extraction rather than passing
vacuously.
"""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
BUILD_SCRIPT = REPO_ROOT / "tools" / "build.sh"

ARTIFACTS = (
    "openphysics-{v}-py3-none-any.whl",
    "openphysics-{v}.tar.gz",
    "openphysics-{v}.vsix",
    "requirements.lock.txt",
)


def _extract(name: str) -> str:
    """The named shell function's source, verbatim from the build script."""
    source = BUILD_SCRIPT.read_text(encoding="utf-8")
    match = re.search(rf"^{name}\(\) \{{$.*?^\}}$", source, re.MULTILINE | re.DOTALL)
    assert match is not None, f"{name}() not found in {BUILD_SCRIPT}"
    return match.group(0)


def _run_archive(root: Path) -> subprocess.CompletedProcess[str]:
    """Run the extracted archive step with the script's own variables bound."""
    script = "\n".join(
        [
            "set -uo pipefail",
            f'ROOT={str(root)!r}',
            'DIST="$ROOT/dist/latest"',
            'ARCHIVE="$ROOT/dist/archive"',
            _extract("build_key"),
            _extract("archive_dist"),
            "archive_dist",
        ]
    )
    return subprocess.run(
        ["bash", "-c", script], capture_output=True, text=True, timeout=60
    )


def _git_repo(root: Path) -> str:
    root.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    subprocess.run(["git", "config", "user.email", "t@example.invalid"], cwd=root, check=True)
    subprocess.run(["git", "config", "user.name", "t"], cwd=root, check=True)
    (root / "f.txt").write_text("x\n", encoding="utf-8")
    subprocess.run(["git", "add", "-A"], cwd=root, check=True)
    subprocess.run(["git", "commit", "-qm", "init"], cwd=root, check=True)
    return subprocess.run(
        ["git", "rev-parse", "--short", "HEAD"],
        cwd=root,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def _seed_build(root: Path, version: str, marker: str = "") -> Path:
    latest = root / "dist" / "latest"
    latest.mkdir(parents=True, exist_ok=True)
    for name in ARTIFACTS:
        (latest / name.format(v=version)).write_text(marker, encoding="utf-8")
    return latest


@pytest.fixture()
def build_root(tmp_path: Path) -> Path:
    return tmp_path / "repo"


def test_a_build_is_archived_under_its_version_and_revision(build_root: Path) -> None:
    head = _git_repo(build_root)
    _seed_build(build_root, "0.1.11")

    result = _run_archive(build_root)

    assert result.returncode == 0, result.stderr
    archived = build_root / "dist" / "archive" / "0.1.11" / head
    assert sorted(p.name for p in archived.iterdir()) == sorted(
        name.format(v="0.1.11") for name in ARTIFACTS
    )


def test_the_artifacts_move_rather_than_copy(build_root: Path) -> None:
    """`latest/` is the newest build only; the archive holds everything older."""
    _git_repo(build_root)
    latest = _seed_build(build_root, "0.1.11")

    assert _run_archive(build_root).returncode == 0

    assert list(latest.iterdir()) == []


def test_two_revisions_of_one_version_coexist(build_root: Path) -> None:
    """The property the revision key exists for: a release build cannot be
    displaced by a dev iteration that claimed the version directory first."""
    first = _git_repo(build_root)
    _seed_build(build_root, "0.1.11")
    assert _run_archive(build_root).returncode == 0

    (build_root / "g.txt").write_text("y\n", encoding="utf-8")
    subprocess.run(["git", "add", "-A"], cwd=build_root, check=True)
    subprocess.run(["git", "commit", "-qm", "second"], cwd=build_root, check=True)
    second = subprocess.run(
        ["git", "rev-parse", "--short", "HEAD"],
        cwd=build_root,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    _seed_build(build_root, "0.1.11")
    assert _run_archive(build_root).returncode == 0

    version_dir = build_root / "dist" / "archive" / "0.1.11"
    assert sorted(p.name for p in version_dir.iterdir()) == sorted([first, second])


def test_an_exact_key_collision_keeps_the_newer_build(build_root: Path) -> None:
    """Same version, same revision, rebuilt: the archived copy is the newest."""
    head = _git_repo(build_root)
    _seed_build(build_root, "0.1.11", marker="OLD")
    assert _run_archive(build_root).returncode == 0
    _seed_build(build_root, "0.1.11", marker="NEW")

    assert _run_archive(build_root).returncode == 0

    archived = build_root / "dist" / "archive" / "0.1.11" / head
    assert (archived / "openphysics-0.1.11.vsix").read_text(encoding="utf-8") == "NEW"


def test_a_dirty_tree_is_keyed_apart_from_a_clean_one(build_root: Path) -> None:
    head = _git_repo(build_root)
    (build_root / "f.txt").write_text("mutated\n", encoding="utf-8")
    _seed_build(build_root, "0.1.11")

    assert _run_archive(build_root).returncode == 0

    assert (build_root / "dist" / "archive" / "0.1.11" / f"{head}-dirty").is_dir()


def test_two_different_dirty_states_collide_on_one_key(build_root: Path) -> None:
    """`-dirty` says only *that* the tree was modified, not how, so two builds
    from different uncommitted states at one commit share a key and the second
    replaces the first. Pinned because it is the archive's one lossy case: a
    dirty build is not retained against another dirty build of the same commit.
    Committing is what makes a build's artifacts durable here."""
    head = _git_repo(build_root)
    (build_root / "f.txt").write_text("first edit\n", encoding="utf-8")
    _seed_build(build_root, "0.1.11", marker="FIRST")
    assert _run_archive(build_root).returncode == 0

    (build_root / "f.txt").write_text("second, different edit\n", encoding="utf-8")
    _seed_build(build_root, "0.1.11", marker="SECOND")
    assert _run_archive(build_root).returncode == 0

    version_dir = build_root / "dist" / "archive" / "0.1.11"
    assert [p.name for p in version_dir.iterdir()] == [f"{head}-dirty"]
    archived = version_dir / f"{head}-dirty"
    assert (archived / "openphysics-0.1.11.vsix").read_text(encoding="utf-8") == "SECOND"


def test_a_checkout_without_git_still_archives(build_root: Path) -> None:
    """An unpacked sdist has no revision to key on; the build must not fail."""
    _seed_build(build_root, "0.1.11")

    result = _run_archive(build_root)

    assert result.returncode == 0, result.stderr
    assert (build_root / "dist" / "archive" / "0.1.11" / "nogit").is_dir()


def test_a_build_without_a_wheel_is_archived_as_unversioned(build_root: Path) -> None:
    """The wheel filename is where the version comes from."""
    head = _git_repo(build_root)
    latest = build_root / "dist" / "latest"
    latest.mkdir(parents=True)
    (latest / "openphysics-0.1.11.vsix").write_text("", encoding="utf-8")
    (latest / "requirements.lock.txt").write_text("", encoding="utf-8")

    assert _run_archive(build_root).returncode == 0

    archived = build_root / "dist" / "archive" / "unversioned" / head
    assert sorted(p.name for p in archived.iterdir()) == [
        "openphysics-0.1.11.vsix",
        "requirements.lock.txt",
    ]


def test_target_specific_vsix_is_archived_with_the_backend_version(build_root: Path) -> None:
    head = _git_repo(build_root)
    latest = _seed_build(build_root, "0.1.16")
    (latest / "openphysics-0.1.16-linux-x64.vsix").write_bytes(b"targeted")
    result = _run_archive(build_root)
    assert result.returncode == 0, result.stderr
    archived = build_root / "dist" / "archive" / "0.1.16" / head
    assert (archived / "openphysics-0.1.16-linux-x64.vsix").read_bytes() == b"targeted"


@pytest.mark.parametrize("state", ["absent", "empty", "leftovers-only"])
def test_a_build_with_nothing_to_archive_is_a_no_op(build_root: Path, state: str) -> None:
    """Including the state that once broke the build: `requirements.lock.txt` is
    a literal path, so an empty output directory needs its own existence test —
    a glob cannot drop it."""
    _git_repo(build_root)
    latest = build_root / "dist" / "latest"
    if state == "empty":
        latest.mkdir(parents=True)
    elif state == "leftovers-only":
        (latest / ".wheel-smoke-venv").mkdir(parents=True)
        (latest / ".gitignore").write_text("", encoding="utf-8")

    result = _run_archive(build_root)

    assert result.returncode == 0, result.stderr
    assert not (build_root / "dist" / "archive").exists()


def test_the_build_script_clears_only_the_latest_directory() -> None:
    """The archive lives under `dist/`, so a clear of `dist/` wholesale would
    destroy what the archive step just rescued."""
    source = BUILD_SCRIPT.read_text(encoding="utf-8")

    assert 'DIST="$ROOT/dist/latest"' in source
    assert 'ARCHIVE="$ROOT/dist/archive"' in source
    assert 'rm -rf "$ROOT/dist"' not in source


def test_the_build_script_is_syntactically_valid() -> None:
    assert shutil.which("bash") is not None
    result = subprocess.run(
        ["bash", "-n", str(BUILD_SCRIPT)], capture_output=True, text=True, timeout=60
    )
    assert result.returncode == 0, result.stderr
