"""A record of the handle's that the cache directory refuses is passed over
(sharing.md § `discovery.py`, § Arrival states).

The verified-object record, a checkpoint's `.objects` file and its
`.unverified` file are each written to a temporary copy moved into place. Where
the cache directory takes no write, the write is passed over, and so is the
removal of its temporary copy, which a directory that cannot be searched
refuses as well: the classification stands as it was made. A database cut
short is observed before the local-failure block, so that is where the
removal's refusal would otherwise leave every read of the checkpoint.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

import pytest

from openphysics.errors import CheckpointIncompleteError
from openphysics.sharing import bookkeeping, operations
from openphysics.sharing.discovery import classify_checkpoint, scan_origin
from openphysics.sharing.materialize import materialize
from openphysics.sharing.origin import (
    DatabaseObservation,
    OriginStore,
    _DatabaseObjectsFiles,
    _DatabaseObservationFiles,
    _VerifiedRecord,
)
from openphysics.sharing_surface import SharingSurface
from openphysics.store import OpenPhysicsStore, ensure_project

import checkpoint_lab


_CHECKPOINT = "a" * 64

#: The modes at which a directory cannot be searched.
_NO_SEARCH = (0o000, 0o200, 0o400, 0o600)


def _write(kind: str, directory: Path, folder: Path) -> None:
    """One write of a memo file of ``kind`` into ``directory``."""
    if kind == "objects":
        _DatabaseObjectsFiles(directory, folder).write(
            _CHECKPOINT, ("b" * 64, 1, 2, 3, "ctime_ns", 4), ("c" * 64,)
        )
    else:
        _DatabaseObservationFiles(directory, folder).write(
            _CHECKPOINT, (1, 2, 3, "ctime_ns", 4), DatabaseObservation("2026-12-05T10:00:00Z")
        )


@pytest.mark.parametrize("kind", ["objects", "observation"])
@pytest.mark.parametrize("mode", _NO_SEARCH, ids=lambda mode: f"{mode:03o}")
def test_a_memo_written_where_the_directory_cannot_be_searched_is_passed_over(
    tmp_path: Path, unreadable: Any, kind: str, mode: int
) -> None:
    """The write returns, and once the mode is back the directory holds
    nothing of it."""
    directory = tmp_path / "cache"
    directory.mkdir()
    unreadable(directory, mode)

    _write(kind, directory, tmp_path / "origin")

    directory.chmod(0o700)
    assert list(directory.iterdir()) == []


@pytest.mark.parametrize("kind", ["objects", "observation"])
def test_a_memo_written_where_the_directory_can_be_searched_but_not_written(
    tmp_path: Path, unreadable: Any, kind: str
) -> None:
    """Guard: a directory that can be searched and not written already passed
    the write over."""
    directory = tmp_path / "cache"
    directory.mkdir()
    unreadable(directory, 0o500)

    _write(kind, directory, tmp_path / "origin")

    directory.chmod(0o700)
    assert list(directory.iterdir()) == []


def test_an_interrupt_while_the_record_starts_again_leaves_as_it_came(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The record's temporary copy is removed before the write's own error is
    raised again; a removal the directory refuses leaves that error as it
    came, an interrupt among them, rather than one `flush` passes over. No
    directory's mode reaches this: the record starts again only where it is
    absent from a directory that can be searched."""
    cache = tmp_path / "cache"
    cache.mkdir()
    folder = tmp_path / "origin"
    record = _VerifiedRecord(
        cache / "verified-objects.jsonl",
        folder,
        _DatabaseObjectsFiles(cache, folder),
        _DatabaseObservationFiles(cache, folder),
    )
    record.add(("d" * 64, 1, 2))
    write_bytes, unlink = Path.write_bytes, Path.unlink

    def interrupted(self: Path, data: bytes) -> int:
        if self.name.endswith(".tmp"):
            raise KeyboardInterrupt
        return write_bytes(self, data)

    def refused(self: Path, missing_ok: bool = False) -> None:
        if self.name.endswith(".tmp"):
            raise PermissionError(13, "Permission denied", str(self))
        unlink(self, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "write_bytes", interrupted)
    monkeypatch.setattr(Path, "unlink", refused)

    with pytest.raises(KeyboardInterrupt):
        record.flush()


# --- the reads of a checkpoint ----------------------------------------------


class _Lab:
    """A workspace with an origin attached, a checkpoint in the origin, and the
    handle `open_origin` opens on it, which keeps its record under
    `.openphysics/sharing/cache/<origin-id>/`."""

    def __init__(self, root: Path, *, cut_short: bool) -> None:
        self.store: OpenPhysicsStore = ensure_project(root / "workspace")
        origin = OriginStore.create(root / "origin", label="Shared", audience="personal")
        self.origin_id = origin.identity().origin_id
        bookkeeping.attach_origin(self.store, origin.identity(), origin.root)
        self.checkpoint = checkpoint_lab.put_database(origin, origin=self.origin_id)
        if cut_short:
            database = origin.database_path(self.checkpoint)
            whole = database.read_bytes()
            database.write_bytes(whole[: len(whole) // 2])
        self.handle = bookkeeping.open_origin(self.store, self.origin_id)
        self.sharing = self.store.paths.openphysics_dir / "sharing"
        self.cache = self.sharing / "cache" / self.origin_id

    def level(self, name: str) -> Path:
        """`.openphysics/sharing/`, its `cache/`, or the origin's cache
        directory, made first."""
        self.cache.mkdir(parents=True, exist_ok=True)
        return {"sharing": self.sharing, "cache": self.sharing / "cache", "origin": self.cache}[name]

    def reads(self) -> dict[str, Callable[[], str]]:
        """The reads that answer a checkpoint's arrival state."""
        surface = SharingSurface(self.store, self.store.paths)

        def listing() -> str:
            (row,) = surface.checkpoints(self.origin_id)["checkpoints"]
            return str(row["arrival"])

        def discovery_pass() -> str:
            surface.discovery_pass()
            return classify_checkpoint(self.handle, self.checkpoint).state

        return {
            "classify_checkpoint": lambda: classify_checkpoint(self.handle, self.checkpoint).state,
            "scan_origin": lambda: scan_origin(self.handle)[self.checkpoint].state,
            "listing": listing,
            "discovery_pass": discovery_pass,
        }

    def operations(self) -> dict[str, Callable[[], Any]]:
        """The operations that read the checkpoint."""
        return {
            "materialize": lambda: materialize(self.handle, self.checkpoint, self.store.paths),
            "preview_pull": lambda: operations.preview_pull(
                self.store, self.store.paths, self.origin_id, self.checkpoint
            ),
        }

    def assert_arriving_and_refused(self) -> None:
        for name, read in self.reads().items():
            assert read() == "arriving", name
        for name, operation in self.operations().items():
            with pytest.raises(CheckpointIncompleteError):
                operation()


@pytest.mark.parametrize("level", ["sharing", "cache", "origin"])
@pytest.mark.parametrize("mode", [0o600, 0o000], ids=lambda mode: f"{mode:03o}")
def test_a_database_cut_short_reads_arriving_where_the_cache_cannot_be_searched(
    tmp_path: Path, unreadable: Any, level: str, mode: int
) -> None:
    """Each read answers the checkpoint `arriving` and raises nothing, and an
    operation that reads it refuses it as incomplete."""
    lab = _Lab(tmp_path, cut_short=True)
    unreadable(lab.level(level), mode)

    lab.assert_arriving_and_refused()


def test_a_database_cut_short_reads_arriving_where_the_cache_directory_is_a_file(
    tmp_path: Path,
) -> None:
    """A regular file where the origin's cache directory stands refuses the
    record's writes whatever the process may do."""
    lab = _Lab(tmp_path, cut_short=True)
    lab.cache.parent.mkdir(parents=True, exist_ok=True)
    lab.cache.write_text("not a directory", encoding="utf-8")

    lab.assert_arriving_and_refused()


def test_a_database_cut_short_reads_arriving_where_the_cache_directory_links_to_one_that_cannot_be_searched(
    tmp_path: Path, unreadable: Any
) -> None:
    """The record's writes follow the link into a directory that cannot be
    searched."""
    lab = _Lab(tmp_path, cut_short=True)
    locked = tmp_path / "locked"
    locked.mkdir()
    lab.cache.parent.mkdir(parents=True, exist_ok=True)
    lab.cache.symlink_to(locked, target_is_directory=True)
    unreadable(locked, 0o000)

    lab.assert_arriving_and_refused()


@pytest.mark.parametrize("level", ["sharing", "cache", "origin"])
@pytest.mark.parametrize("mode", [0o000, 0o100, 0o400, 0o600], ids=lambda mode: f"{mode:03o}")
def test_all_reads_agree_on_a_whole_database_where_the_cache_takes_no_write(
    tmp_path: Path, unreadable: Any, level: str, mode: int
) -> None:
    """Guard: a database that arrived whole is read in the local-failure block,
    which already took a cache that cannot be written. Every read answers one
    state and raises nothing: `arriving` where the scratch copy cannot be made,
    and then each operation refuses the checkpoint as incomplete; `complete`
    where a directory above the origin's can be searched and the origin's own
    still takes a write, and then each operation reads it."""
    lab = _Lab(tmp_path, cut_short=False)
    unreadable(lab.level(level), mode)

    states = {name: read() for name, read in lab.reads().items()}
    (state,) = set(states.values())
    assert state in ("arriving", "complete"), states
    for operation in lab.operations().values():
        if state == "arriving":
            with pytest.raises(CheckpointIncompleteError):
                operation()
        else:
            operation()


@pytest.mark.parametrize("mode", [0o000, 0o500, 0o600])
def test_the_settled_database_keeps_its_window_through_local_failures(
    tmp_path: Path, unreadable: Any, monkeypatch: pytest.MonkeyPatch, mode: int,
) -> None:
    from openphysics.daemon import _log_local_failures
    from openphysics.sharing import discovery
    from types import SimpleNamespace
    from unittest.mock import Mock

    lab = _Lab(tmp_path, cut_short=True)
    unreadable(lab.level("origin"), mode)
    surface = SharingSurface(lab.store, lab.store.paths)
    backend = SimpleNamespace(logger=Mock())
    logged: set[str] = set()
    states = []
    for second in (0, 10, 20, 30, 40, 50):
        monkeypatch.setattr(discovery, "utc_now", lambda: f"2026-12-05T10:00:{second:02d}Z")
        report = surface.discovery_pass()
        _log_local_failures(backend, report, logged)
        states.append(bool(report.local_failures))

    assert states == [False, False, False, True, True, True]
    assert backend.logger.recovered.call_count == 0
    assert logged == {lab.origin_id}

    lab.cache.chmod(0o700)
    report = surface.discovery_pass()
    _log_local_failures(backend, report, logged)
    assert classify_checkpoint(lab.handle, lab.checkpoint).state == "invalid"
    backend.logger.recovered.assert_called_once()


@pytest.mark.parametrize("restored_at", [10, 40])
def test_restored_cache_persists_the_window_for_a_fresh_handle(
    tmp_path: Path, unreadable: Any, monkeypatch: pytest.MonkeyPatch, restored_at: int,
) -> None:
    from openphysics.sharing import discovery

    lab = _Lab(tmp_path, cut_short=True)
    unreadable(lab.level("origin"), 0o500)
    monkeypatch.setattr(discovery, "utc_now", lambda: "2026-12-05T10:00:00Z")
    assert classify_checkpoint(lab.handle, lab.checkpoint).state == "arriving"

    lab.cache.chmod(0o700)
    monkeypatch.setattr(discovery, "utc_now", lambda: f"2026-12-05T10:00:{restored_at:02d}Z")
    classify_checkpoint(lab.handle, lab.checkpoint)
    fresh = OriginStore(lab.handle.root, verified=lab.cache / "verified-objects.jsonl")
    monkeypatch.setattr(discovery, "utc_now", lambda: "2026-12-05T10:00:40Z")
    assert classify_checkpoint(fresh, lab.checkpoint).state == "invalid"


def test_a_late_observation_keeps_the_earliest_date_for_its_key(tmp_path: Path) -> None:
    handle = OriginStore(tmp_path, verified=tmp_path / "cache" / "verified-objects.jsonl")
    key = (1, 2, 3, "ctime_ns", 4)
    early = DatabaseObservation("2026-12-05T10:00:00Z")
    late = DatabaseObservation("2026-12-05T10:00:10Z")
    handle.note_database_observation(_CHECKPOINT, key, early)
    handle.note_database_observation(_CHECKPOINT, key, late)
    assert handle.database_observation(_CHECKPOINT, key) == early
