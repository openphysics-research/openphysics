"""Stamp-based shared-working-dir resolution (`_resolve_shared_dir`).

The shared dir is named by the target label but identified by a hidden
`.openphysics-target` stamp, so a target rename or a human folder-rename never
orphans it. Covers: stamp-based reuse across renames, slug-collision isolation
between distinct targets, foreign/unstamped-dir rejection, and the faithful slug's
path-safety.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from openphysics.errors import OpenPhysicsError
from openphysics.mcp.comm_tools import (
    _TARGET_STAMP_NAME,
    _read_target_stamp,
    _resolve_shared_dir,
    _write_target_stamp,
)
from openphysics.project import target_dir_faithful_slug


def test_resolve_creates_and_stamps_label_named_dir(tmp_path: Path) -> None:
    root = tmp_path / "calculations"
    shared = _resolve_shared_dir(root, "target-abc", 0, "Lambda relation A")
    assert shared.name == "Lambda-relation-A.0"
    assert _read_target_stamp(shared) == ("target-abc", 0)


def test_resolve_reuses_by_stamp_after_folder_rename(tmp_path: Path) -> None:
    root = tmp_path / "calculations"
    first = _resolve_shared_dir(root, "target-abc", 0, "Original")
    (first / "calculation.md").write_text("work")
    # A human renames the folder on disk; the stamp stays with it.
    renamed = first.parent / "human-renamed-this"
    first.rename(renamed)
    # Re-resolving finds it by stamp, not name — same dir, work preserved.
    again = _resolve_shared_dir(root, "target-abc", 0, "Original")
    assert again == renamed
    assert (again / "calculation.md").read_text() == "work"


def test_resolve_refuses_to_make_a_second_folder_when_the_stamp_cannot_be_read(
    tmp_path: Path, chmod,
) -> None:
    root = tmp_path / "code"
    original = root / "manual-name"
    original.mkdir(parents=True)
    _write_target_stamp(original, "target-abc", 0)
    chmod(original / _TARGET_STAMP_NAME, 0)

    with pytest.raises(OpenPhysicsError, match="working directory stamp .*Permission denied"):
        _resolve_shared_dir(root, "target-abc", 0, "Original")

    assert list(root.iterdir()) == [original]


def test_resolve_reuses_by_stamp_after_label_change(tmp_path: Path) -> None:
    root = tmp_path / "calculations"
    first = _resolve_shared_dir(root, "target-abc", 0, "Old Label")
    # The target is renamed; a later brief resolves with the new label but the
    # same (target, revision) — reused by stamp, keeping the original-named dir.
    again = _resolve_shared_dir(root, "target-abc", 0, "A Completely New Label")
    assert again == first
    assert again.name == "Old-Label.0"


def test_distinct_revisions_get_distinct_dirs(tmp_path: Path) -> None:
    root = tmp_path / "calculations"
    r0 = _resolve_shared_dir(root, "target-abc", 0, "T")
    r1 = _resolve_shared_dir(root, "target-abc", 1, "T")
    assert r0 != r1
    assert r0.name == "T.0" and r1.name == "T.1"
    assert _read_target_stamp(r0) == ("target-abc", 0)
    assert _read_target_stamp(r1) == ("target-abc", 1)


def test_slug_collision_between_distinct_targets_isolates(tmp_path: Path) -> None:
    # Two distinct targets whose labels slug identically must NOT share a dir:
    # the second is suffixed past the first (detected by the first's stamp).
    root = tmp_path / "calculations"
    a = _resolve_shared_dir(root, "target-aaa", 0, "A/B ratio")
    b = _resolve_shared_dir(root, "target-bbb", 0, "A:B ratio")
    assert target_dir_faithful_slug("A/B ratio") == target_dir_faithful_slug("A:B ratio")
    assert a != b
    assert _read_target_stamp(a) == ("target-aaa", 0)
    assert _read_target_stamp(b) == ("target-bbb", 0)


def test_foreign_unstamped_dir_at_name_is_never_adopted(tmp_path: Path) -> None:
    # A hand-created (or crash-orphaned) dir at the exact computed name has no
    # stamp — the resolver must suffix past it, never adopt it.
    root = tmp_path / "calculations"
    root.mkdir(parents=True)
    (root / "T.0").mkdir()
    (root / "T.0" / "stranger.txt").write_text("not ours")
    resolved = _resolve_shared_dir(root, "target-abc", 0, "T")
    assert resolved != root / "T.0"
    assert _read_target_stamp(resolved) == ("target-abc", 0)
    # The foreign dir is left untouched.
    assert (root / "T.0" / "stranger.txt").exists()
    assert not (root / "T.0" / _TARGET_STAMP_NAME).exists()


def test_foreign_malformed_stamp_dir_is_never_adopted(tmp_path: Path) -> None:
    root = tmp_path / "calculations"
    root.mkdir(parents=True)
    (root / "T.0").mkdir()
    (root / "T.0" / _TARGET_STAMP_NAME).write_text("{not valid json")
    resolved = _resolve_shared_dir(root, "target-abc", 0, "T")
    assert resolved != root / "T.0"
    assert _read_target_stamp(resolved) == ("target-abc", 0)


def test_read_stamp_rejects_bool_revision(tmp_path: Path) -> None:
    # `True` is an int subclass; a stamp with a bool revision must not match.
    d = tmp_path / "d"
    d.mkdir()
    (d / _TARGET_STAMP_NAME).write_text(
        json.dumps({"target_id": "target-abc", "revision": True})
    )
    assert _read_target_stamp(d) is None


def test_read_stamp_none_for_missing_and_mistyped(tmp_path: Path) -> None:
    d = tmp_path / "d"
    d.mkdir()
    assert _read_target_stamp(d) is None  # no stamp
    (d / _TARGET_STAMP_NAME).write_text(json.dumps(["not", "a", "dict"]))
    assert _read_target_stamp(d) is None  # non-dict
    (d / _TARGET_STAMP_NAME).write_text(json.dumps({"target_id": 42, "revision": 0}))
    assert _read_target_stamp(d) is None  # mistyped target_id


def test_faithful_slug_is_a_safe_single_segment() -> None:
    for label, expected_safe in [
        ("../../etc/passwd", True),
        ("a/b\\c", True),
        (".", True),
        ("..", True),
        ("", True),
        ("   ", True),
        ("CON", True),
        ("a" * 500, True),
        ("Résumé δ² coupling", True),
    ]:
        slug = target_dir_faithful_slug(label)
        assert "/" not in slug and "\\" not in slug
        assert slug not in {".", ".."}
        assert "\x00" not in slug
        assert slug != ""
        assert not slug.startswith(".")


def test_faithful_slug_keeps_distinct_labels_distinct() -> None:
    # Faithful (case/most-punctuation preserving): unlike a lossy slug, distinct
    # labels stay distinct segments.
    assert target_dir_faithful_slug("Beta Function") != target_dir_faithful_slug(
        "beta function"
    )
    assert target_dir_faithful_slug("f(Delta)") != target_dir_faithful_slug("f(delta)")


def test_write_then_read_roundtrip(tmp_path: Path) -> None:
    d = tmp_path / "d"
    d.mkdir()
    _write_target_stamp(d, "target-xyz", 3)
    assert _read_target_stamp(d) == ("target-xyz", 3)


def test_concurrent_same_loop_briefs_converge_on_one_dir(tmp_path: Path) -> None:
    # Two briefs resolving the SAME (target, revision) concurrently must converge
    # on a single stamped dir, not fork into `T.0` and `T.0-2` (the create-then-
    # stamp race the `_stamp_settles_to` poll closes).
    import threading

    root = tmp_path / "calculations"
    barrier = threading.Barrier(8)
    results: list[Path] = []
    lock = threading.Lock()

    def worker() -> None:
        barrier.wait()  # release all threads at once to maximize contention
        d = _resolve_shared_dir(root, "target-abc", 0, "T")
        with lock:
            results.append(d)

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert len(results) == 8
    assert len({str(d) for d in results}) == 1, (
        f"concurrent same-loop resolution forked into {sorted({d.name for d in results})}"
    )
    # Exactly one shared dir exists on disk, correctly stamped.
    dirs = [p for p in root.iterdir() if p.is_dir()]
    assert len(dirs) == 1
    assert _read_target_stamp(dirs[0]) == ("target-abc", 0)
