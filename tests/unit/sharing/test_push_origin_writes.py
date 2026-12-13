"""What a Push leaves in its origin when a write is interrupted, per sharing.md
§ Write order and § Publishing Push.

The manifest is written the way an object is: a file at its path that does not
hold exactly its bytes is not the checkpoint and is written over, and one that
does is left with its directory fsynced, so a resumed step 4 leaves it durable.
A Push names each temporary copy it writes into the origin for its file and its
attempt, the manifest's and the note's among them, and the attempt's resumed
step 2 removes those a stopped process left, whoever else is writing beside
them.
"""

from __future__ import annotations

import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from openphysics.errors import ConflictError
from openphysics.sharing import bookkeeping
from openphysics.sharing import origin as origin_module
from openphysics.sharing.canonical import object_hash
from openphysics.sharing.discovery import classify_checkpoint
from openphysics.sharing.origin import OriginStore, manifest_bytes
from openphysics.sharing.publish import (
    abandon_attempt,
    prepare_push,
    publish_attempt,
    recover_push,
)
from openphysics.sharing.types import PublishAttempt
from openphysics.store import OpenPhysicsStore


class SimulatedCrash(BaseException):
    """A process dying mid-step: no handler catches it and nothing after it runs."""


@pytest.fixture()
def store(workspace: OpenPhysicsStore) -> OpenPhysicsStore:
    for index in range(6):
        part = workspace.paths.root / "write-up" / f"part{index}.tex"
        part.parent.mkdir(parents=True, exist_ok=True)
        part.write_text(f"\\section{{Part {index}}}\n", encoding="utf-8")
    return workspace


@pytest.fixture()
def mine(store: OpenPhysicsStore, tmp_path: Path) -> OriginStore:
    origin = OriginStore.create(tmp_path / "mine", label="Mine", audience="personal")
    bookkeeping.attach_origin(store, origin.identity(), origin.root)
    return origin


def _preview(store: OpenPhysicsStore, origin: OriginStore) -> PublishAttempt:
    bookkeeping.select_scope(store, origin.identity().origin_id, ())
    return prepare_push(store, store.paths, origin, collaborator_name="Ada", scope=())


def _state(store: OpenPhysicsStore, attempt: PublishAttempt) -> str:
    return store.get_sharing_publish_attempt(attempt.attempt_id)["state"]


def _temporaries(origin: OriginStore) -> list[str]:
    return sorted(path.name for path in origin.root.rglob("*.tmp"))


def _recorded_complete(store: OpenPhysicsStore, origin: OriginStore, attempt: PublishAttempt) -> None:
    assert _state(store, attempt) == "recorded"
    fresh = OriginStore(origin.root)
    assert classify_checkpoint(fresh, attempt.checkpoint_id).state == "complete"
    assert fresh.checkpoint_path(attempt.checkpoint_id).read_bytes() == manifest_bytes(
        attempt.manifest
    )


def test_a_push_over_a_torn_file_at_its_checkpoints_path_publishes_the_manifest(
    store: OpenPhysicsStore, mine: OriginStore
) -> None:
    """A file at the attempt's checkpoint path that is not its manifest — half
    of it, as a transport that does not honour the fsync order leaves it — is
    written over, so the base the draft records is the checkpoint the origin
    holds (library-015)."""
    attempt = _preview(store, mine)
    path = mine.checkpoint_path(attempt.checkpoint_id)
    whole = manifest_bytes(attempt.manifest)
    path.parent.mkdir(parents=True)
    path.write_bytes(whole[: len(whole) // 2])

    publish_attempt(store, store.paths, mine, attempt.attempt_id)

    _recorded_complete(store, mine, attempt)
    assert bookkeeping.read_draft(store, attempt.origin_id).base_checkpoint == attempt.checkpoint_id


def test_a_resumed_step_4_makes_its_checkpoint_durable(
    store: OpenPhysicsStore, mine: OriginStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A process that died between the manifest's replace and its directory's
    fsync left the file in place: the resumed step 4 finds it and fsyncs the
    checkpoint's directory before the attempt records `published`
    (library-015)."""
    attempt = _preview(store, mine)
    real = origin_module._fsync_directory

    def die_at_the_checkpoints_fsync(directory: Path) -> None:
        if (Path(directory) / "checkpoint.json").exists():
            raise SimulatedCrash("between the replace and the directory fsync")
        real(directory)

    monkeypatch.setattr(origin_module, "_fsync_directory", die_at_the_checkpoints_fsync)
    with pytest.raises(SimulatedCrash):
        publish_attempt(store, store.paths, mine, attempt.attempt_id)
    assert _state(store, attempt) == "objects_written"
    assert mine.checkpoint_path(attempt.checkpoint_id).is_file()

    fsynced: list[str] = []

    def recording(directory: Path) -> None:
        fsynced.append(Path(directory).name)
        real(directory)

    monkeypatch.setattr(origin_module, "_fsync_directory", recording)
    recover_push(store, store.paths, OriginStore(mine.root))

    assert attempt.checkpoint_id in fsynced
    _recorded_complete(store, mine, attempt)


_DIE_INSIDE_WRITE_OBJECTS = textwrap.dedent(
    """
    import os, sys
    from pathlib import Path
    from openphysics.store import OpenPhysicsStore
    from openphysics.sharing import bookkeeping, publish, origin as origin_module

    root, origin_id, attempt_id = sys.argv[1:4]
    store = OpenPhysicsStore(Path(root))
    origin = bookkeeping.open_origin(store, origin_id)
    origin_module._WRITE_BATCH = 2
    real = origin_module.make_durable
    calls = []

    def make_durable(paths):
        calls.append(1)
        if len(calls) == 2:
            os._exit(86)
        return real(paths)

    origin_module.make_durable = make_durable
    publish.publish_attempt(store, store.paths, origin, attempt_id)
    """
)


def _kill_inside_write_objects(
    store: OpenPhysicsStore, origin: OriginStore, attempt: PublishAttempt
) -> list[str]:
    """Confirm the attempt in another process and kill it with its second batch
    of copies written and not yet placed: no handler runs, as when a daemon
    dies. Returns the temporaries it left."""
    killed = subprocess.run(
        [
            sys.executable,
            "-c",
            _DIE_INSIDE_WRITE_OBJECTS,
            str(store.paths.root),
            attempt.origin_id,
            attempt.attempt_id,
        ],
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert killed.returncode == 86, killed.stderr
    assert _state(store, attempt) == "prepared"
    left = [name for name in _temporaries(origin) if name.endswith(f".{attempt.attempt_id}.tmp")]
    assert len(left) == 2 and left == _temporaries(origin)
    return left


def test_a_push_killed_inside_write_objects_leaves_no_copy_once_resumed(
    store: OpenPhysicsStore, mine: OriginStore
) -> None:
    """A process killed with a batch of copies written and not yet placed skips
    every handler: the copies stay in the shared folder. They are named for
    the attempt, and its resumed step 2 removes them; another attempt's copy
    beside them is left for its own Push (library-029)."""
    attempt = _preview(store, mine)
    _kill_inside_write_objects(store, mine, attempt)
    beside = mine.object_path(object_hash(b"another Push's object"))
    beside.parent.mkdir(parents=True, exist_ok=True)
    foreign = beside.parent / f".{beside.name}.push-00000000000000ff.tmp"
    foreign.write_bytes(b"another Push's object")

    recover_push(store, store.paths, OriginStore(mine.root))

    _recorded_complete(store, mine, attempt)
    assert _temporaries(mine) == [foreign.name]


def test_a_resumed_attempt_removes_its_copy_of_an_object_another_push_placed(
    store: OpenPhysicsStore, mine: OriginStore
) -> None:
    """A copy the stopped run left for an object the origin has since come to
    hold whole is not written again, and is still removed (library-029)."""
    attempt = _preview(store, mine)
    left = _kill_inside_write_objects(store, mine, attempt)
    name = left[0].split(".")[1]
    copy = mine.object_path(name).parent / left[0]
    OriginStore(mine.root).write_object(copy.read_bytes())
    assert OriginStore(mine.root).verify_object_bytes(name)

    publish_attempt(store, store.paths, OriginStore(mine.root), attempt.attempt_id)

    _recorded_complete(store, mine, attempt)
    assert _temporaries(mine) == []


_DIE_AT_A_REPLACE = textwrap.dedent(
    """
    import os, sys
    from pathlib import Path
    from openphysics.store import OpenPhysicsStore
    from openphysics.sharing import bookkeeping, publish

    root, origin_id, attempt_id, stop = sys.argv[1:5]
    store = OpenPhysicsStore(Path(root))
    origin = bookkeeping.open_origin(store, origin_id)
    real = os.replace

    def replace(source, destination):
        destination = Path(destination)
        if stop == "manifest":
            stopped = destination.name == "checkpoint.json"
        else:
            stopped = destination.parent.name == "notes"
        if stopped:
            os._exit(86)
        return real(source, destination)

    os.replace = replace
    publish.publish_attempt(store, store.paths, origin, attempt_id)
    """
)


def _kill_at_the_replace(
    store: OpenPhysicsStore, origin: OriginStore, attempt: PublishAttempt, stop: str
) -> str:
    """Confirm the attempt in another process and kill it with the manifest's
    or the note's temporary written and not yet moved into place: no handler
    runs, as when a daemon dies. Returns the temporary it left."""
    killed = subprocess.run(
        [
            sys.executable,
            "-c",
            _DIE_AT_A_REPLACE,
            str(store.paths.root),
            attempt.origin_id,
            attempt.attempt_id,
            stop,
        ],
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert killed.returncode == 86, killed.stderr
    assert _state(store, attempt) == "objects_written"
    (left,) = _temporaries(origin)
    return left


@pytest.mark.parametrize("route", ["retry", "recovery", "abandonment"])
def test_a_push_stopped_at_its_manifests_replace_leaves_no_temporary_once_resumed(
    store: OpenPhysicsStore, mine: OriginStore, route: str
) -> None:
    """The manifest's temporary copy is named for the attempt, so the
    attempt's retry, its recovery and its abandonment each remove the one a
    stopped process left in the checkpoint's directory (library-037)."""
    attempt = _preview(store, mine)
    left = _kill_at_the_replace(store, mine, attempt, "manifest")
    assert left == f".checkpoint.json.{attempt.attempt_id}.tmp"
    assert (mine.checkpoint_path(attempt.checkpoint_id).parent / left).is_file()

    if route == "retry":
        publish_attempt(store, store.paths, OriginStore(mine.root), attempt.attempt_id)
        _recorded_complete(store, mine, attempt)
    elif route == "recovery":
        recover_push(store, store.paths, OriginStore(mine.root))
        _recorded_complete(store, mine, attempt)
    else:
        abandon_attempt(store, attempt.attempt_id)
        assert _state(store, attempt) == "abandoned"
    assert _temporaries(mine) == []


@pytest.mark.parametrize("route", ["retry", "recovery", "abandonment"])
def test_a_push_stopped_at_its_notes_replace_leaves_no_temporary_once_recorded(
    store: OpenPhysicsStore, mine: OriginStore, route: str
) -> None:
    """The note's temporary copy is named for the attempt: a retry and a
    recovery remove the one a stopped process left in `notes/` and record the
    Push with its note. The checkpoint is written, so an abandonment is
    refused and the temporary stays until the next retry removes it
    (library-037)."""
    bookkeeping.select_scope(store, mine.identity().origin_id, ())
    attempt = prepare_push(
        store, store.paths, mine, collaborator_name="Ada", scope=(), label="Two-loop check"
    )
    left = _kill_at_the_replace(store, mine, attempt, "note")
    assert left == f".{attempt.checkpoint_id}.json.{attempt.attempt_id}.tmp"
    assert (mine.root / "notes" / left).is_file()

    if route == "abandonment":
        with pytest.raises(ConflictError):
            abandon_attempt(store, attempt.attempt_id)
        assert _state(store, attempt) == "objects_written"
        assert _temporaries(mine) == [left]
        route = "retry"
    if route == "retry":
        publish_attempt(store, store.paths, OriginStore(mine.root), attempt.attempt_id)
    else:
        recover_push(store, store.paths, OriginStore(mine.root))
    _recorded_complete(store, mine, attempt)
    assert OriginStore(mine.root).read_note(attempt.checkpoint_id).label == "Two-loop check"
    assert _temporaries(mine) == []


@pytest.mark.parametrize("route", ["retry", "recovery"])
@pytest.mark.parametrize("since", ["the staged note removed", "the note edited"])
def test_a_resumed_push_that_writes_no_note_still_removes_the_notes_temporary(
    store: OpenPhysicsStore, mine: OriginStore, route: str, since: str
) -> None:
    """A Push stopped at the replace of its note's temporary, and resumed
    where it writes no note of its own (its staged note gone, or the note
    edited since by a collaborator): the retry and the recovery record it and
    leave no temporary of the attempt in `notes/` (library-037)."""
    bookkeeping.select_scope(store, mine.identity().origin_id, ())
    attempt = prepare_push(
        store, store.paths, mine, collaborator_name="Ada", scope=(), label="Two-loop check"
    )
    left = _kill_at_the_replace(store, mine, attempt, "note")
    if since == "the staged note removed":
        staging = store.paths.openphysics_dir / "sharing" / "staging" / attempt.attempt_id
        (staging / "note.json").unlink()
    else:
        OriginStore(mine.root).set_note(
            attempt.checkpoint_id, collaborator_name="Grace", label="Edited"
        )
    assert left in _temporaries(mine)

    if route == "retry":
        publish_attempt(store, store.paths, OriginStore(mine.root), attempt.attempt_id)
    else:
        recover_push(store, store.paths, OriginStore(mine.root))

    _recorded_complete(store, mine, attempt)
    assert _temporaries(mine) == []
