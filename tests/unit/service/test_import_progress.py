"""The import's per-item progress snapshot and its cross-process lock.

A copy runs at destination-disk speed inside the import request, so a panel
draws it: the snapshot names the item being copied and counts its files, and
is published only while an import is running. The import folder's mutation
section — the copy and the removal — holds a lock no second process on the
same project can cross.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from openphysics.chat_import import FetchedShare
from openphysics.chat_import.prefetch import SharePrefetchCache
from openphysics.oscompat import FileLock
from openphysics.service import BackendService


def _tree(root: Path, names: list[str]) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    for name in names:
        target = root / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(name, encoding="utf-8")
    return root


def test_the_pre_count_walks_through_symlinked_directories(
    project_root: Path, tmp_path: Path
) -> None:
    """The count must agree with what the copy descends into, and the copy
    follows a directory symlink rather than reproducing the link."""
    linked = _tree(tmp_path / "linked", ["one.md", "two.md"])
    source = _tree(tmp_path / "source", ["own.md"])
    try:
        (source / "elsewhere").symlink_to(linked, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("symlink creation is unavailable on this host")
    backend = BackendService(project_root, process="daemon")

    assert backend._count_onboard_files([(str(source), "do_not_build")]) == 3


def test_the_pre_count_counts_a_single_file_source_once(
    project_root: Path, tmp_path: Path
) -> None:
    lone = tmp_path / "note.md"
    lone.write_text("x", encoding="utf-8")
    backend = BackendService(project_root, process="daemon")

    assert backend._count_onboard_files(
        [(str(lone), "do_not_build"), (str(tmp_path / "absent.md"), "do_not_build")]
    ) == 1


def test_the_snapshot_names_each_item_and_counts_its_files(
    project_root: Path, tmp_path: Path
) -> None:
    source = _tree(tmp_path / "source", ["a.md", "nested/b.md", "nested/c.md"])
    lone = tmp_path / "lone.md"
    lone.write_text("x", encoding="utf-8")
    backend = BackendService(project_root, process="daemon")
    backend.initialize_project()
    observed: list[dict[str, Any]] = []
    tick = backend._import_progress_tick

    def recording_tick(count: int = 1) -> None:
        tick(count)
        observed.append(backend.import_progress())

    backend._import_progress_tick = recording_tick  # type: ignore[method-assign]

    backend.import_material(
        [str(source), str(lone)], client_request_id="panel-row-3"
    )

    assert [
        (s["path"], s["done_items"], s["total_items"], s["client_request_id"])
        for s in observed
    ] == [
        (str(source), 1, 3, "panel-row-3"),
        (str(source), 2, 3, "panel-row-3"),
        (str(source), 3, 3, "panel-row-3"),
        (str(lone), 1, 1, "panel-row-3"),
    ]
    assert backend.import_progress() == {"active": False}


def test_a_share_link_names_its_url_without_a_counter(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    observed: list[dict[str, Any]] = []
    backend = BackendService(project_root, process="daemon")
    backend.initialize_project()

    def fetcher(link, *, timeout=20.0):
        observed.append(backend.import_progress())
        return FetchedShare(
            link=link,
            payload={
                "snapshot_name": "Cuts",
                "chat_messages": [{"sender": "human", "index": 0, "text": "hi"}],
            },
            title="Cuts",
            fetched_at="2026-07-02T12:00:00Z",
        )

    monkeypatch.setattr(
        "openphysics.chat_import.prefetch.shared_prefetch_cache",
        SharePrefetchCache(fetcher=fetcher),
    )
    url = "https://claude.ai/share/bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"

    backend.import_material(share_links=[url])

    assert observed == [{"active": True, "url": url}]


def test_nothing_is_published_outside_an_import(
    project_root: Path, tmp_path: Path
) -> None:
    """The copy helper reports against the running import only; called on its
    own it has no run to report against and must not invent one."""
    source = _tree(tmp_path / "source", ["a.md", "b.md"])
    backend = BackendService(project_root, process="daemon")
    backend.initialize_project()

    backend._copy_onboard_paths([(str(source), "do_not_build")])

    assert backend.import_progress() == {"active": False}


def test_the_snapshot_clears_when_the_import_returns(
    project_root: Path, tmp_path: Path
) -> None:
    backend = BackendService(project_root, process="daemon")
    backend.initialize_project()

    outcome = backend.import_material([str(tmp_path / "absent.md")])

    assert [row["path"] for row in outcome["skipped"]] == [str(tmp_path / "absent.md")]
    assert backend.import_progress() == {"active": False}


def test_an_import_holds_the_cross_process_lock_over_its_copy(
    project_root: Path, tmp_path: Path
) -> None:
    """A second process copying into the same folder would allocate the same
    destination name. Probe the OS lock from inside the copy: it is held, and
    released once the section returns."""
    source = _tree(tmp_path / "source", ["a.md"])
    backend = BackendService(project_root, process="daemon")
    backend.initialize_project()
    lock_path = backend.paths.openphysics_dir / "onboarding.lock"
    probes: list[str] = []
    copy_paths = backend._copy_onboard_paths

    def probing_copy(items):
        try:
            with FileLock(lock_path, timeout_seconds=0.05).acquire():
                probes.append("acquired")
        except TimeoutError:
            probes.append("blocked")
        return copy_paths(items)

    backend._copy_onboard_paths = probing_copy  # type: ignore[method-assign]

    backend.import_material([str(source)])

    assert probes == ["blocked"]
    with FileLock(lock_path, timeout_seconds=0.05).acquire():
        pass


def test_a_removal_holds_the_same_lock(project_root: Path, tmp_path: Path) -> None:
    """A removal deletes a tree another process's copy may be walking, so it
    takes the same section."""
    source = _tree(tmp_path / "source", ["a.md"])
    backend = BackendService(project_root, process="daemon")
    backend.initialize_project()
    backend.import_material([str(source)])
    lock_path = backend.paths.openphysics_dir / "onboarding.lock"
    probes: list[str] = []
    remove = backend._remove_import_artifact

    def probing_remove(relative):
        try:
            with FileLock(lock_path, timeout_seconds=0.05).acquire():
                probes.append("acquired")
        except TimeoutError:
            probes.append("blocked")
        return remove(relative)

    backend._remove_import_artifact = probing_remove  # type: ignore[method-assign]

    backend.remove_material("document", "openphysics-imports/source")

    assert probes == ["blocked"]
    assert not (project_root / "openphysics-imports" / "source").exists()
