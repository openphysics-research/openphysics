"""The origin folder: its identity file, its object store, the manifest codec,
and a checkpoint's database file."""

from __future__ import annotations

import io
import json
import lzma
import os
import shutil
import sys
from pathlib import Path
from typing import Any

import pytest

from openphysics.errors import (
    CheckpointInvalidError,
    CheckpointUnsupportedError,
    ConflictError,
    NotFoundError,
    OriginUnavailableError,
    ValidationError,
)
from openphysics.sharing import SHARING_FORMAT_VERSION
from openphysics.sharing.canonical import canonical_json, object_hash
from openphysics.sharing.discovery import classify_checkpoint
from openphysics.sharing.origin import (
    ORIGIN_FILE_NAME,
    OriginFileUnreadableError,
    OriginStore,
    checkpoint_id_for,
    manifest_bytes,
    manifest_from_json,
    manifest_to_json,
    parse_checkpoint,
)
from openphysics.sharing.types import (
    CheckpointDatabase,
    CreatedWith,
    IdentityEvent,
    Manifest,
    ProvenanceEntry,
    UnitDisposition,
    UnitRef,
)
from openphysics.store.migration import SCHEMA_VERSION

import checkpoint_lab
from read_spies import counting_reads, named_pipe, returns_within, wrap_reads


def make_origin(root: Path) -> OriginStore:
    return OriginStore.create(root, label="Group calculations", audience="collaborators")


#: One empty checkpoint database the codec's manifests name.
_DATABASE = checkpoint_lab.a_database()


def a_manifest(**overrides: Any) -> Manifest:
    """A manifest exercising every field and every disposition shape."""
    payload = {
        "format_version": SHARING_FORMAT_VERSION,
        "origin": "origin-3f9c1a7b04e2d856",
        "collaborator_name": "Ada",
        "created_at": "2026-09-27T10:11:12Z",
        "created_with": CreatedWith(backend="0.1.16", frontend="0.1.17"),
        "database": checkpoint_lab.record(_DATABASE),
        "scope": ("user_notes", "preferences"),
        "settings": {
            "research_context": {
                "research_question": "Is the two-loop term finite?",
                "conventions": ["natural units"],
            },
            "operational_preferences": dict(checkpoint_lab.PREFERENCES),
        },
        "provenance": (
            ProvenanceEntry(
                source="f" * 64,
                kind="units",
                scope=(),
                units=(
                    UnitDisposition(
                        unit=UnitRef(family="goal", unit_id="target-12cd"),
                        disposition="retained",
                        events=(
                            IdentityEvent(
                                kind="substitution",
                                member_family="node",
                                source_ref="node-aa11",
                                local_ref="node-bb22",
                            ),
                            IdentityEvent(
                                kind="removal",
                                member_family="node",
                                source_ref="node-cc33",
                                decision="kept_flagged",
                            ),
                        ),
                    ),
                ),
            ),
            ProvenanceEntry(source="9" * 64, kind="full", scope=("user_notes",)),
        ),
    }
    payload.update(overrides)
    return checkpoint_lab.a_manifest(**payload)


def names_file(object_hash_: str, path: str = "write-up/a.tex") -> Any:
    """A database mutation adding one research file naming ``object_hash_``."""

    def mutate(conn: Any) -> None:
        conn.execute(
            "INSERT INTO checkpoint_files (family, anchor, path, object_hash) "
            "VALUES ('research_file', '{\"kind\":\"project\"}', ?, ?)",
            (path, object_hash_),
        )

    return mutate


# --- the origin file ------------------------------------------------------


def test_create_writes_the_identity_file_once(tmp_path: Path) -> None:
    origin = make_origin(tmp_path / "shared")
    identity = origin.identity()
    assert identity.label == "Group calculations"
    assert identity.audience == "collaborators"
    assert identity.format_version == SHARING_FORMAT_VERSION
    assert identity.origin_id.startswith("origin-")
    assert identity.created_at.endswith("Z")
    assert (origin.root / "checkpoints").is_dir()
    assert (origin.root / "objects").is_dir()


def test_creating_an_origin_makes_each_directory_it_makes_durable_in_its_holder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An origin created two directories below an existing one: the folder,
    its missing parent, `checkpoints/` and `objects/` are each made durable in
    the directory holding them."""
    root = tmp_path / "new-a" / "new-b"
    fsynced = _fsynced_directories(monkeypatch)

    origin = make_origin(root)

    assert (origin.root / "checkpoints").is_dir() and (origin.root / "objects").is_dir()
    assert sorted(fsynced) == sorted([root, root.parent, tmp_path])
    make_origin(tmp_path / "shared")
    with pytest.raises(ConflictError):
        make_origin(tmp_path / "shared")


def test_an_origin_needs_a_label_and_a_known_audience(tmp_path: Path) -> None:
    with pytest.raises(ValidationError):
        OriginStore.create(tmp_path / "a", label="  ", audience="personal")
    with pytest.raises(ValidationError):
        OriginStore.create(tmp_path / "b", label="x", audience="everyone")  # type: ignore[arg-type]


def test_a_folder_with_no_origin_file_is_unavailable(tmp_path: Path) -> None:
    origin = OriginStore(tmp_path / "gone")
    with pytest.raises(OriginUnavailableError):
        origin.identity()
    with pytest.raises(OriginUnavailableError):
        origin.list_checkpoint_ids()


@pytest.mark.parametrize(
    "raw",
    [b"{not json", b"[" * 100_000 + b"]" * 100_000, b'{"a":' * 50_000 + b"1" + b"}" * 50_000],
    ids=["unparseable", "deep-array", "deep-object"],
)
def test_a_malformed_origin_file_is_a_validation_error(tmp_path: Path, raw: bytes) -> None:
    origin = make_origin(tmp_path / "shared")
    (origin.root / ORIGIN_FILE_NAME).write_bytes(raw)
    with pytest.raises(ValidationError):
        origin.identity()


def test_an_origin_id_of_the_wrong_shape_is_refused(tmp_path: Path) -> None:
    origin = make_origin(tmp_path / "shared")
    (origin.root / ORIGIN_FILE_NAME).write_bytes(
        canonical_json(
            {
                "format_version": 1,
                "origin_id": "../escape",
                "label": "x",
                "audience": "personal",
                "created_at": "2026-09-27T10:11:12Z",
            }
        )
    )
    with pytest.raises(ValidationError):
        origin.identity()


def test_an_origin_label_that_does_not_encode_as_utf8_is_ill_typed(tmp_path: Path) -> None:
    """An escaped lone surrogate decodes, and would reach the store on attach:
    the origin file is malformed."""
    origin = make_origin(tmp_path / "shared")
    path = origin.root / ORIGIN_FILE_NAME
    payload = json.loads(path.read_bytes())
    payload["label"] = "Group \ud800"
    path.write_bytes(json.dumps(payload).encode("ascii"))
    with pytest.raises(ValidationError):
        origin.identity()


# --- objects --------------------------------------------------------------


def test_an_object_lives_under_the_first_two_characters_of_its_hash(tmp_path: Path) -> None:
    origin = make_origin(tmp_path / "shared")
    stored = origin.write_object(b"unit bytes")
    assert stored == object_hash(b"unit bytes")
    assert origin.object_path(stored) == origin.root / "objects" / stored[:2] / stored
    assert origin.has_object(stored)
    assert origin.read_object(stored) == b"unit bytes"
    assert origin.verify_object(stored)


def test_writing_the_same_bytes_twice_is_one_object(tmp_path: Path) -> None:
    origin = make_origin(tmp_path / "shared")
    first = origin.write_object(b"same")
    before = origin.object_path(first).stat().st_mtime_ns
    assert origin.write_object(b"same") == first
    assert origin.object_path(first).stat().st_mtime_ns == before


def test_a_missing_object_is_not_found(tmp_path: Path) -> None:
    origin = make_origin(tmp_path / "shared")
    with pytest.raises(NotFoundError):
        origin.read_object("a" * 64)
    assert origin.verify_object("a" * 64) is False


def test_reading_an_object_verifies_its_digest(tmp_path: Path) -> None:
    origin = make_origin(tmp_path / "shared")
    stored = origin.write_object(b"unit bytes")
    origin.object_path(stored).write_bytes(b"tampered")
    fresh = OriginStore(origin.root)
    with pytest.raises(ValidationError):
        fresh.read_object(stored)
    assert fresh.verify_object(stored) is False


def test_a_file_under_an_objects_name_that_does_not_verify_is_written_over(
    tmp_path: Path,
) -> None:
    """sharing.md §"Objects and integrity": a file at an object's path whose
    bytes do not hash to its name is not that object."""
    origin = make_origin(tmp_path / "shared")
    name = object_hash(b"unit bytes")
    held = origin.object_path(name)
    held.parent.mkdir(parents=True, exist_ok=True)
    held.write_bytes(b"torn")

    fresh = OriginStore(origin.root)
    assert fresh.write_object(b"unit bytes") == name

    assert held.read_bytes() == b"unit bytes"
    assert OriginStore(origin.root).verify_object(name)
    assert [path.name for path in held.parent.iterdir()] == [name]


def test_a_present_object_that_verifies_is_left_untouched(tmp_path: Path) -> None:
    origin = make_origin(tmp_path / "shared")
    name = origin.write_object(b"unit bytes")
    held = origin.object_path(name)
    os.utime(held, ns=(1_000_000_000, 1_000_000_000))

    assert OriginStore(origin.root).write_object(b"unit bytes") == name

    assert held.stat().st_mtime_ns == 1_000_000_000
    assert held.read_bytes() == b"unit bytes"


def test_a_settled_invalid_checkpoint_heals_when_its_object_is_written_over(
    tmp_path: Path,
) -> None:
    """Discovery rereads an `invalid` checkpoint on every pass, so the pass after
    a publisher writes the object over its torn copy reports it `complete`."""
    from dataclasses import replace

    from openphysics.sharing.discovery import classify_checkpoint

    origin = make_origin(tmp_path / "shared")
    name = origin.write_object(b"unit bytes")
    checkpoint_id = checkpoint_lab.put_database(
        origin, names_file(name), origin=origin.identity().origin_id
    )
    origin.object_path(name).write_bytes(b"torn")

    watcher = OriginStore(origin.root)
    first = classify_checkpoint(watcher, checkpoint_id)
    assert first.state == "arriving"
    long_ago = replace(
        first,
        unverified=tuple(
            replace(signature, first_seen_at="2000-01-01T00:00:00Z")
            for signature in first.unverified
        ),
    )
    settled = classify_checkpoint(watcher, checkpoint_id, previous=long_ago)
    assert settled.state == "invalid"

    OriginStore(origin.root).write_object(b"unit bytes")

    assert classify_checkpoint(watcher, checkpoint_id, previous=settled).state == (
        "complete"
    )


def test_an_object_path_needs_a_hash(tmp_path: Path) -> None:
    origin = make_origin(tmp_path / "shared")
    with pytest.raises(ValidationError):
        origin.object_path("../escape")


# --- the write order ------------------------------------------------------


def test_every_object_and_the_database_are_durable_before_the_manifest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    origin = make_origin(tmp_path / "shared")
    from openphysics.sharing import origin as origin_module

    trace: list[tuple[str, str]] = []
    real_replace = os.replace
    real_fsync = os.fsync

    def traced_replace(source: Any, destination: Any) -> None:
        trace.append(("replace", Path(destination).name))
        real_replace(source, destination)

    def traced_fsync(descriptor: int) -> None:
        trace.append(("fsync", str(os.fstat(descriptor).st_ino)))
        real_fsync(descriptor)

    monkeypatch.setattr(origin_module.os, "replace", traced_replace)
    monkeypatch.setattr(origin_module.os, "fsync", traced_fsync)

    hashes = [origin.write_object(f"body {index}".encode()) for index in range(3)]
    manifest = a_manifest(origin=origin.identity().origin_id, provenance=())
    staged = tmp_path / "database.db.xz"
    staged.write_bytes(_DATABASE)
    origin.write_database(checkpoint_id_for(manifest), staged, manifest.database)
    checkpoint_id = origin.write_checkpoint(manifest)

    replaced = [name for kind, name in trace if kind == "replace"]
    assert replaced == [*hashes, "database.db.xz", "checkpoint.json"]
    assert checkpoint_id == checkpoint_id_for(manifest)
    # Each write is: fsync the temporary file, replace it into place, fsync the
    # directory. So a replace is always flanked by fsyncs, each object's is
    # followed by `objects/`'s own fsync for the `<aa>` it made, the database's
    # by `checkpoints/`'s for the directory it made, and the manifest's is the
    # last one of all.
    kinds = [kind for kind, _ in trace]
    assert kinds == ["fsync", "replace", "fsync", "fsync"] * 3 + [
        "fsync",
        "replace",
        "fsync",
        "fsync",
    ] + ["fsync", "replace", "fsync"]
    assert not list(origin.root.rglob("*.tmp"))


def _bare_origin(root: Path) -> OriginStore:
    """An origin a transport delivered without its empty `objects/` and
    `checkpoints/`, so a write makes every directory on its way."""
    origin = make_origin(root)
    shutil.rmtree(origin.root / "objects")
    shutil.rmtree(origin.root / "checkpoints")
    return origin


def _fsynced_directories(monkeypatch: pytest.MonkeyPatch) -> list[Path]:
    """Every directory the origin module fsyncs from here on, in order."""
    from openphysics.sharing import origin as origin_module

    fsynced: list[Path] = []
    real = origin_module._fsync_directory

    def recording(directory: Path) -> None:
        fsynced.append(Path(directory))
        real(directory)

    monkeypatch.setattr(origin_module, "_fsync_directory", recording)
    return fsynced


def _beside(payload: bytes, count: int) -> list[bytes]:
    """``count`` other payloads whose objects live in the same `objects/<aa>/`."""
    prefix = object_hash(payload)[:2]
    found: list[bytes] = []
    index = 0
    while len(found) < count:
        candidate = f"beside {index}".encode()
        if object_hash(candidate)[:2] == prefix:
            found.append(candidate)
        index += 1
    return found


@pytest.mark.parametrize(
    "write", ["write_object", "write_objects", "write_database", "write_checkpoint", "set_note"]
)
def test_a_write_makes_each_directory_it_creates_durable_in_the_one_holding_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, write: str
) -> None:
    """Before a write returns, the directory holding every directory it made
    is fsynced after that directory's own: `objects/` for a new `<aa>`, the
    origin's folder for a new `objects/`, `checkpoints/` or `notes/`, and
    `checkpoints/` once for a new checkpoint's directory. A second write that
    makes no directory — an object into an existing `<aa>`, the database or
    the manifest beside the other, a second note — fsyncs its own directory
    alone (library-018)."""
    origin = _bare_origin(tmp_path / "shared")
    root = origin.root
    manifest = a_manifest(origin=origin.identity().origin_id, provenance=())
    checkpoint_id = checkpoint_id_for(manifest)
    checkpoint = root / "checkpoints" / checkpoint_id
    staged = tmp_path / "database.db.xz"
    staged.write_bytes(_DATABASE)
    if write == "set_note":
        origin.write_checkpoint(manifest)
    fsynced = _fsynced_directories(monkeypatch)

    if write == "write_object":
        name = origin.write_object(b"one")
        expected = [origin.object_path(name).parent, root / "objects", root]
    elif write == "write_objects":
        names = origin.write_objects([b"one", b"two"])
        expected = [
            *dict.fromkeys(origin.object_path(name).parent for name in names),
            root / "objects",
            root,
        ]
    elif write == "write_database":
        origin.write_database(checkpoint_id, staged, manifest.database)
        expected = [checkpoint, root / "checkpoints", root]
    elif write == "write_checkpoint":
        origin.write_checkpoint(manifest)
        expected = [checkpoint, root / "checkpoints", root]
    else:
        origin.set_note(checkpoint_id, collaborator_name="Ada", label="x")
        expected = [root / "notes", root]
    assert fsynced == expected
    fsynced.clear()

    if write == "write_object":
        (beside,) = _beside(b"one", 1)
        origin.write_object(beside)
        again = [origin.object_path(name).parent]
    elif write == "write_objects":
        (beside,) = _beside(b"one", 1)
        origin.write_objects([beside])
        again = [origin.object_path(names[0]).parent]
    elif write == "write_database":
        origin.write_checkpoint(manifest)
        again = [checkpoint]
    elif write == "write_checkpoint":
        origin.write_database(checkpoint_id, staged, manifest.database)
        again = [checkpoint]
    else:
        origin.set_note(checkpoint_id, collaborator_name="Ada", label="y")
        again = [root / "notes"]
    assert fsynced == again


def test_a_transport_conflict_copy_is_not_a_checkpoint(tmp_path: Path) -> None:
    origin = make_origin(tmp_path / "shared")
    checkpoint_id = origin.write_checkpoint(a_manifest(origin=origin.identity().origin_id))
    checkpoints = origin.root / "checkpoints"
    conflict = checkpoints / f"{checkpoint_id} (1)"
    conflict.mkdir()
    (conflict / "checkpoint.json").write_bytes(b"conflict copy")
    (checkpoints / checkpoint_id / "checkpoint (1).json").write_bytes(b"conflict copy")
    (checkpoints / "notes.txt").write_bytes(b"stray")
    (checkpoints / f"{'e' * 64}.json").write_bytes(b"a file where a directory belongs")
    assert origin.list_checkpoint_ids() == (checkpoint_id,)


def test_a_directory_without_its_manifest_is_not_a_checkpoint(tmp_path: Path) -> None:
    """A Push that has not reached its last step leaves a checkpoint's directory
    holding its database alone; it is passed by (sharing.md § Checkpoints)."""
    origin = make_origin(tmp_path / "shared")
    manifest = a_manifest(origin=origin.identity().origin_id)
    staged = tmp_path / "database.db.xz"
    staged.write_bytes(_DATABASE)
    origin.write_database(checkpoint_id_for(manifest), staged, manifest.database)
    assert origin.list_checkpoint_ids() == ()
    checkpoint_id = origin.write_checkpoint(manifest)
    assert origin.list_checkpoint_ids() == (checkpoint_id,)


def test_a_checkpoint_is_one_directory_holding_its_manifest_and_its_database(
    tmp_path: Path,
) -> None:
    origin = make_origin(tmp_path / "shared")
    checkpoint_id = checkpoint_id_for(a_manifest(origin=origin.identity().origin_id))
    directory = origin.root / "checkpoints" / checkpoint_id
    assert origin.checkpoint_path(checkpoint_id) == directory / "checkpoint.json"
    assert origin.database_path(checkpoint_id) == directory / "database.db.xz"


# --- the database file ------------------------------------------------------


def test_write_database_places_the_staged_file_and_leaves_one_that_verifies(
    tmp_path: Path,
) -> None:
    origin = make_origin(tmp_path / "shared")
    manifest = a_manifest(origin=origin.identity().origin_id)
    checkpoint_id = checkpoint_id_for(manifest)
    staged = tmp_path / "database.db.xz"
    staged.write_bytes(_DATABASE)

    origin.write_database(checkpoint_id, staged, manifest.database)
    path = origin.database_path(checkpoint_id)
    assert path.read_bytes() == _DATABASE
    os.utime(path, ns=(1_000_000_000, 1_000_000_000))
    OriginStore(origin.root).write_database(checkpoint_id, staged, manifest.database)
    assert path.stat().st_mtime_ns == 1_000_000_000
    assert OriginStore(origin.root).verify_database_bytes(checkpoint_id, manifest.database)
    assert not list(origin.root.rglob("*.tmp"))


def test_a_file_under_the_databases_name_that_does_not_verify_is_written_over(
    tmp_path: Path,
) -> None:
    """A file at the database's path whose bytes do not hash to the manifest's
    value is not that database, and a resumed step 2 writes it over
    (sharing.md § Write order)."""
    origin = make_origin(tmp_path / "shared")
    manifest = a_manifest(origin=origin.identity().origin_id)
    checkpoint_id = checkpoint_id_for(manifest)
    path = origin.database_path(checkpoint_id)
    path.parent.mkdir(parents=True)
    path.write_bytes(_DATABASE[: len(_DATABASE) // 2])
    staged = tmp_path / "database.db.xz"
    staged.write_bytes(_DATABASE)

    OriginStore(origin.root).write_database(checkpoint_id, staged, manifest.database)

    assert path.read_bytes() == _DATABASE


def test_a_staged_database_that_does_not_hash_to_its_record_is_refused(
    tmp_path: Path,
) -> None:
    origin = make_origin(tmp_path / "shared")
    manifest = a_manifest(origin=origin.identity().origin_id)
    checkpoint_id = checkpoint_id_for(manifest)
    staged = tmp_path / "database.db.xz"
    staged.write_bytes(_DATABASE + b"torn")
    with pytest.raises(ValidationError):
        origin.write_database(checkpoint_id, staged, manifest.database)
    assert not origin.database_path(checkpoint_id).exists()
    assert not list(origin.root.rglob("*.tmp"))


def test_copy_database_hashes_and_decompresses_what_it_reads(tmp_path: Path) -> None:
    origin = make_origin(tmp_path / "shared")
    compressed = checkpoint_lab.a_database()
    checkpoint_id = checkpoint_lab.put(
        origin,
        a_manifest(origin=origin.identity().origin_id, database=checkpoint_lab.record(compressed)),
        database=compressed,
    )
    record = origin.read_checkpoint(checkpoint_id).manifest.database
    copy = tmp_path / "copy.db"

    read = origin.copy_database(checkpoint_id, record, copy)

    assert (read.verified, read.fault, read.read) == (True, None, True)
    import sqlite3

    conn = sqlite3.connect(copy)
    try:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
    finally:
        conn.close()


def _copied_checkpoint(tmp_path: Path) -> tuple[OriginStore, str, CheckpointDatabase]:
    """An origin holding one checkpoint whose database copies: the origin, the
    checkpoint's id and its database's record."""
    origin = make_origin(tmp_path / "shared")
    compressed = checkpoint_lab.a_database()
    checkpoint_id = checkpoint_lab.put(
        origin,
        a_manifest(origin=origin.identity().origin_id, database=checkpoint_lab.record(compressed)),
        database=compressed,
    )
    return origin, checkpoint_id, origin.read_checkpoint(checkpoint_id).manifest.database


class _ClosingFails:
    """A destination whose writes land and whose close fails, as a deferred
    write error is reported at the close."""

    def __init__(self, raw: Any) -> None:
        self._raw = raw

    def write(self, data: bytes) -> int:
        return self._raw.write(data)

    def __enter__(self) -> _ClosingFails:
        return self

    def __exit__(self, *exc_info: Any) -> None:
        import errno

        self._raw.close()
        raise OSError(errno.EIO, "Input/output error")


def test_a_destination_copy_database_cannot_write_raises_a_local_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The local copy's failure is the machine's: a destination that cannot be
    opened, whose write fails, or whose close fails raises `LocalFailureError`,
    naming no directory, the system's error its cause with its `errno`, and
    no unreadable origin file (sharing.md § origin.py)."""
    import builtins
    import errno

    from openphysics.sharing import origin as origin_module
    from openphysics.sharing.database import LocalFailureError

    origin, checkpoint_id, record = _copied_checkpoint(tmp_path)

    with pytest.raises(LocalFailureError) as unopened:
        origin.copy_database(checkpoint_id, record, tmp_path / "not-there" / "copy.db")
    assert unopened.value.directory is None
    assert isinstance(unopened.value.__cause__, FileNotFoundError)
    assert unopened.value.__cause__.errno == errno.ENOENT
    assert not isinstance(unopened.value, OriginFileUnreadableError)

    class Full(origin_module.Decompression):
        def feed(self, chunk: bytes) -> None:
            raise OSError(errno.ENOSPC, "No space left on device")

    with monkeypatch.context() as patch:
        patch.setattr(origin_module, "Decompression", Full)
        with pytest.raises(LocalFailureError) as unwritten:
            origin.copy_database(checkpoint_id, record, tmp_path / "copy.db", remembered=False)
    assert unwritten.value.directory is None
    assert unwritten.value.__cause__.errno == errno.ENOSPC
    assert str(unwritten.value) == "[Errno 28] No space left on device"
    assert not isinstance(unwritten.value, OriginFileUnreadableError)

    closing = tmp_path / "closing.db"

    def opening(file: Any, *args: Any, **kwargs: Any) -> Any:
        raw = builtins.open(file, *args, **kwargs)
        return _ClosingFails(raw) if Path(file) == closing else raw

    with monkeypatch.context() as patch:
        patch.setattr(origin_module, "open", opening, raising=False)
        with pytest.raises(LocalFailureError) as unclosed:
            origin.copy_database(checkpoint_id, record, closing, remembered=False)
    assert unclosed.value.directory is None
    assert unclosed.value.__cause__.errno == errno.EIO
    assert not isinstance(unclosed.value, OriginFileUnreadableError)


def test_an_origin_database_copy_database_may_not_read_is_an_unreadable_origin_file(
    tmp_path: Path,
) -> None:
    """The origin's database file that the user may not read raises
    `OriginFileUnreadableError` with the system's reason, and no local
    failure (sharing.md § origin.py)."""
    if sys.platform == "win32" or (hasattr(os, "geteuid") and os.geteuid() == 0):
        pytest.skip("a file's mode binds only an unprivileged user on POSIX")
    from openphysics.sharing.database import LocalFailureError

    origin, checkpoint_id, record = _copied_checkpoint(tmp_path)
    path = origin.database_path(checkpoint_id)
    path.chmod(0)
    try:
        with pytest.raises(OriginFileUnreadableError, match="Permission denied") as refused:
            origin.copy_database(checkpoint_id, record, tmp_path / "again.db", remembered=False)
    finally:
        path.chmod(0o600)
    assert not isinstance(refused.value, LocalFailureError)


class _OsFailing:
    """`os` as `origin.py` sees it, whose ``at``-th call of ``name``, `fstat`
    or `stat`, fails with an I/O error, as one on a network mount can."""

    def __init__(self, name: str, at: int) -> None:
        self.name = name
        self.at = at
        self.calls = 0

    def fstat(self, descriptor: int) -> os.stat_result:
        return self._call("fstat", os.fstat, descriptor)

    def stat(self, path: Any, *args: Any, **kwargs: Any) -> os.stat_result:
        return self._call("stat", os.stat, path, *args, **kwargs)

    def _call(self, name: str, real: Any, *args: Any, **kwargs: Any) -> os.stat_result:
        import errno

        if name == self.name:
            self.calls += 1
            if self.calls == self.at:
                raise OSError(errno.EIO, "Input/output error")
        return real(*args, **kwargs)

    def __getattr__(self, name: str) -> Any:
        return getattr(os, name)


@pytest.mark.parametrize(
    ("call", "at"),
    [
        ("fstat", 1),
        ("fstat", 2),
        ("file_key", 1),
        ("file_key", 2),
        ("file_key", 3),
        ("stat", 1),
    ],
    ids=[
        "the descriptor's status before the read",
        "the descriptor's status after the read",
        "the descriptor's key before the read",
        "the descriptor's key after the read",
        "the path's key",
        "the path's status",
    ],
)
def test_each_call_copy_database_makes_on_the_origins_file_that_fails_is_an_unreadable_origin_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, call: str, at: int
) -> None:
    """The status of the origin's descriptor taken before the read and after
    it, each key of the file, over its descriptor before the read and after it
    and over its path, and the status of its path, failing: each is the
    origin's file that cannot be read, naming the path and the system's reason
    (sharing.md § origin.py), and no local failure."""
    import errno

    from openphysics.sharing import origin as origin_module
    from openphysics.sharing.database import LocalFailureError

    origin, checkpoint_id, record = _copied_checkpoint(tmp_path)
    path = origin.database_path(checkpoint_id)
    if call in ("fstat", "stat"):
        failing: Any = _OsFailing(call, at)
        monkeypatch.setattr(origin_module, "os", failing)
        reason = "Input/output error"
    else:
        real = origin_module.file_key
        calls = {"n": 0}
        reason = "source changed while its version was read"

        def file_key(read: os.stat_result, source: Any = None) -> Any:
            calls["n"] += 1
            if calls["n"] == at:
                raise OSError(errno.EAGAIN, reason)
            return real(read, source)

        monkeypatch.setattr(origin_module, "file_key", file_key)

    with pytest.raises(OriginFileUnreadableError) as refused:
        origin.copy_database(checkpoint_id, record, tmp_path / "copy.db", remembered=False)

    assert str(refused.value) == f"{path}: {reason}"
    assert not isinstance(refused.value, LocalFailureError)


def test_a_database_read_wrong_is_not_read_again_while_its_file_holds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A database that read whole with the wrong digest is remembered by its
    file's key, and a remembered read answers without reading it; a read without
    the caches reads it whatever they hold (ruling R40)."""
    origin = make_origin(tmp_path / "shared")
    compressed = checkpoint_lab.a_database()
    checkpoint_id = checkpoint_lab.put(
        origin,
        a_manifest(origin=origin.identity().origin_id, database=checkpoint_lab.record(compressed)),
        database=checkpoint_lab.compress(b"not the database"),
    )
    record = origin.read_checkpoint(checkpoint_id).manifest.database
    first = origin.copy_database(checkpoint_id, record, tmp_path / "first.db")
    assert (first.verified, first.read) == (False, True)

    reads = counting_reads(monkeypatch, origin.database_path(checkpoint_id))
    again = origin.copy_database(checkpoint_id, record, tmp_path / "again.db")
    assert (again.verified, again.read) == (False, False)
    assert reads.total == 0
    forced = origin.copy_database(
        checkpoint_id, record, tmp_path / "forced.db", remembered=False
    )
    assert (forced.verified, forced.read, forced.fault) == (False, True, None)
    assert reads.total > 0


def test_a_database_that_is_not_there_is_not_found(tmp_path: Path) -> None:
    origin = make_origin(tmp_path / "shared")
    manifest = a_manifest(origin=origin.identity().origin_id)
    checkpoint_id = origin.write_checkpoint(manifest)
    with pytest.raises(NotFoundError):
        origin.copy_database(checkpoint_id, manifest.database, tmp_path / "copy.db")
    assert origin.verify_database_bytes(checkpoint_id, manifest.database) is False


def test_bytes_that_are_not_one_xz_stream_do_not_decompress(tmp_path: Path) -> None:
    origin = make_origin(tmp_path / "shared")
    for name, raw in (
        ("not-xz", b"plain bytes"),
        ("cut-short", _DATABASE[: len(_DATABASE) // 2]),
        ("trailing", _DATABASE + b"more"),
    ):
        manifest = a_manifest(
            origin=origin.identity().origin_id,
            database=CheckpointDatabase(
                hash=object_hash(raw),
                size=len(raw),
                raw_size=len(lzma.decompress(_DATABASE)),
                schema_version=SCHEMA_VERSION,
            ),
            collaborator_name=name,
        )
        checkpoint_id = checkpoint_lab.put(origin, manifest, database=raw)
        read = origin.copy_database(checkpoint_id, manifest.database, tmp_path / f"{name}.db")
        assert read.verified and read.fault == "the database does not decompress", name


def test_a_database_that_expands_past_its_raw_size_is_decompressed_no_further(
    tmp_path: Path,
) -> None:
    """The manifest's `database.raw_size` bounds the decompression: a stream that
    would yield more is refused, and the copy holds no byte past that size
    (sharing.md § Reading a checkpoint, step 1)."""
    origin = make_origin(tmp_path / "shared")
    raw = lzma.decompress(_DATABASE)
    bomb = checkpoint_lab.compress(raw + bytes(8 * 1024 * 1024))
    manifest = a_manifest(
        origin=origin.identity().origin_id,
        database=checkpoint_lab.record(bomb, raw_size=len(raw)),
    )
    checkpoint_id = checkpoint_lab.put(origin, manifest, database=bomb)
    copy = tmp_path / "copy.db"

    read = origin.copy_database(checkpoint_id, manifest.database, copy)

    assert read.verified and read.fault == "the database decompresses past its raw size"
    assert copy.stat().st_size <= len(raw)


# --- the manifest codec ---------------------------------------------------


def test_a_manifest_round_trips_byte_for_byte_and_hashes_to_its_id(
    tmp_path: Path,
) -> None:
    origin = make_origin(tmp_path / "shared")
    manifest = a_manifest(origin=origin.identity().origin_id)
    payload = manifest_bytes(manifest)
    checkpoint_id = origin.write_checkpoint(manifest)

    assert checkpoint_id == checkpoint_id_for(manifest) == object_hash(payload)
    assert origin.checkpoint_path(checkpoint_id).read_bytes() == payload
    read = origin.read_checkpoint(checkpoint_id)
    assert read.checkpoint_id == checkpoint_id
    assert manifest_bytes(read.manifest) == payload
    assert manifest_from_json(manifest_to_json(manifest)) == read.manifest


def test_the_manifest_carries_every_required_key(tmp_path: Path) -> None:
    payload = json.loads(manifest_bytes(a_manifest()))
    assert set(payload) == {
        "format_version",
        "origin",
        "collaborator_name",
        "created_at",
        "scope",
        "created_with",
        "database",
        "settings",
        "provenance",
    }


def test_the_manifest_sorts_every_array(tmp_path: Path) -> None:
    payload = json.loads(manifest_bytes(a_manifest()))
    assert payload["scope"] == ["preferences", "user_notes"]
    assert [entry["source"] for entry in payload["provenance"]] == ["9" * 64, "f" * 64]


def test_the_manifest_names_its_database_its_makers_and_its_settings(
    tmp_path: Path,
) -> None:
    payload = json.loads(manifest_bytes(a_manifest()))
    record = checkpoint_lab.record(_DATABASE)
    assert payload["database"] == {
        "hash": record.hash,
        "size": record.size,
        "raw_size": record.raw_size,
        "schema_version": SCHEMA_VERSION,
    }
    assert payload["created_with"] == {"backend": "0.1.16", "frontend": "0.1.17"}
    assert payload["settings"]["research_context"] == {
        "research_question": "Is the two-loop term finite?",
        "conventions": ["natural units"],
    }
    assert set(payload["settings"]) == {"research_context", "operational_preferences"}
    bare = manifest_to_json(
        a_manifest(created_with=CreatedWith(backend="0.1.16"), scope=(), settings={})
    )
    assert bare["created_with"] == {"backend": "0.1.16", "frontend": None}
    assert bare["settings"] == {}


def test_a_disposition_flattens_its_events_into_two_arrays(tmp_path: Path) -> None:
    payload = json.loads(manifest_bytes(a_manifest()))
    disposition = payload["provenance"][1]["units"][0]
    assert disposition == {
        "family": "goal",
        "id": "target-12cd",
        "disposition": "retained",
        "substitutions": [
            {"family": "node", "from": "node-aa11", "to": "node-bb22"}
        ],
        "removals": [
            {"family": "node", "id": "node-cc33", "decision": "kept_flagged"}
        ],
    }
    assert "revisit" not in payload["provenance"][1]


def test_a_disposition_with_no_events_omits_both_arrays() -> None:
    payload = manifest_to_json(
        a_manifest(
            provenance=(
                ProvenanceEntry(
                    source="9" * 64,
                    kind="full",
                    units=(
                        UnitDisposition(
                            unit=UnitRef(family="goal", unit_id="target-1"),
                            disposition="rejected",
                        ),
                    ),
                ),
            )
        )
    )
    assert payload["provenance"][0]["units"][0] == {
        "family": "goal",
        "id": "target-1",
        "disposition": "rejected",
    }


def test_the_base_entrys_units_are_an_empty_array() -> None:
    payload = manifest_to_json(
        a_manifest(provenance=(ProvenanceEntry(source="9" * 64, kind="full"),))
    )
    assert payload["provenance"][0] == {
        "source": "9" * 64,
        "kind": "full",
        "order": 0,
        "scope": [],
        "units": [],
    }


@pytest.mark.parametrize(
    "mutate",
    [
        pytest.param(lambda payload: payload.pop("origin"), id="missing-key"),
        pytest.param(lambda payload: payload.pop("database"), id="missing-database"),
        pytest.param(lambda payload: payload.update(scope={}), id="scope-not-array"),
        pytest.param(
            lambda payload: payload.update(created_at=17), id="created-at-not-text"
        ),
        pytest.param(
            lambda payload: payload["created_with"].pop("frontend"),
            id="created-with-missing-frontend",
        ),
        pytest.param(
            lambda payload: payload["created_with"].update(backend=1),
            id="created-with-backend-not-text",
        ),
        pytest.param(
            lambda payload: payload["database"].update(hash="not-a-hash"),
            id="database-hash-not-a-hash",
        ),
        pytest.param(
            lambda payload: payload["database"].update(size=-1),
            id="database-size-negative",
        ),
        pytest.param(
            lambda payload: payload["database"].update(size=True),
            id="database-size-a-boolean",
        ),
        pytest.param(
            lambda payload: payload["database"].update(schema_version="4"),
            id="database-schema-version-not-an-integer",
        ),
        pytest.param(
            lambda payload: payload["database"].pop("raw_size"),
            id="database-raw-size-absent",
        ),
        pytest.param(
            lambda payload: payload["database"].update(raw_size=-1),
            id="database-raw-size-negative",
        ),
        pytest.param(
            lambda payload: payload["database"].update(tables=[]),
            id="database-foreign-key",
        ),
        pytest.param(
            lambda payload: payload.update(settings=[]), id="settings-not-an-object"
        ),
        pytest.param(
            lambda payload: payload["settings"].update(node={}),
            id="settings-a-family-that-is-not-a-settings-family",
        ),
        pytest.param(
            lambda payload: payload.update(scope=["user_notes"]),
            id="settings-of-a-family-the-scope-does-not-carry",
        ),
        pytest.param(
            lambda payload: payload["settings"]["research_context"].update(
                conventions="natural units"
            ),
            id="settings-its-family-refuses",
        ),
        pytest.param(
            lambda payload: payload["provenance"][1]["units"][0].update(
                substitutions=[]
            ),
            id="empty-substitutions",
        ),
        pytest.param(
            lambda payload: payload["provenance"].append(payload["provenance"][0]),
            id="source-twice",
        ),
        pytest.param(
            lambda payload: payload["provenance"][0].update(
                adopted_scope=["user_notes"], considered_scope=[], considered_kind=5, order=2
            ),
            id="considered-kind-not-a-string",
        ),
    ],
)
def test_a_structural_fault_is_a_validation_error(mutate: Any) -> None:
    payload = manifest_to_json(a_manifest())
    mutate(payload)
    with pytest.raises(ValidationError):
        manifest_from_json(payload)


@pytest.mark.parametrize(
    "mutate",
    [
        pytest.param(
            lambda payload: payload["scope"].append("telemetry"), id="unknown-scope-key"
        ),
        pytest.param(
            lambda payload: payload["settings"].update(sketchbook={}),
            id="unknown-settings-family",
        ),
        pytest.param(
            lambda payload: payload["database"].update(schema_version=SCHEMA_VERSION + 1),
            id="database-schema-above-this-builds",
        ),
        pytest.param(
            lambda payload: payload["provenance"][1]["units"][0].update(
                disposition="deferred"
            ),
            id="unknown-disposition",
        ),
        pytest.param(
            lambda payload: payload["provenance"][0].update(kind="partial"),
            id="unknown-provenance-kind",
        ),
        pytest.param(
            lambda payload: payload["provenance"][0].update(
                adopted_scope=["user_notes"], considered_scope=[],
                considered_kind="partial", order=2,
            ),
            id="unknown-considered-kind",
        ),
        pytest.param(
            lambda payload: payload["provenance"][1]["units"][0]["removals"][0].update(
                decision="archived"
            ),
            id="unknown-removal-decision",
        ),
        pytest.param(
            lambda payload: payload["provenance"][1]["units"][0].update(family="widget"),
            id="unknown-disposition-family",
        ),
        pytest.param(
            lambda payload: payload["provenance"][1]["units"][0]["substitutions"][
                0
            ].update(family="widget"),
            id="unknown-substitution-family",
        ),
        pytest.param(
            lambda payload: payload["provenance"][1]["units"][0]["removals"][0].update(
                family="gizmo"
            ),
            id="unknown-removal-family",
        ),
    ],
)
def test_an_unknown_name_is_an_unsupported_checkpoint(mutate: Any) -> None:
    payload = manifest_to_json(a_manifest())
    mutate(payload)
    with pytest.raises(CheckpointUnsupportedError):
        manifest_from_json(payload)


def test_a_manifest_whose_bytes_do_not_hash_to_its_name_is_invalid(
    tmp_path: Path,
) -> None:
    origin = make_origin(tmp_path / "shared")
    checkpoint_id = origin.write_checkpoint(a_manifest(origin=origin.identity().origin_id))
    path = origin.checkpoint_path(checkpoint_id)
    path.write_bytes(path.read_bytes() + b" ")
    with pytest.raises(CheckpointInvalidError):
        origin.read_checkpoint(checkpoint_id)


def test_a_checkpoint_that_is_not_there_is_not_found(tmp_path: Path) -> None:
    origin = make_origin(tmp_path / "shared")
    with pytest.raises(NotFoundError):
        origin.read_checkpoint("a" * 64)


def test_writing_into_a_folder_that_is_not_an_origin_is_refused(tmp_path: Path) -> None:
    origin = OriginStore(tmp_path / "not-an-origin")
    with pytest.raises(OriginUnavailableError):
        origin.write_object(b"stray")
    with pytest.raises(OriginUnavailableError):
        origin.write_checkpoint(a_manifest())
    assert not (tmp_path / "not-an-origin").exists()


def test_a_null_event_array_is_ill_typed() -> None:
    payload = manifest_to_json(a_manifest())
    payload["provenance"][1]["units"][0]["substitutions"] = None
    with pytest.raises(ValidationError):
        manifest_from_json(payload)


# --- the codec is exact in both directions --------------------------------


def test_a_decoded_checkpoint_re_encodes_to_the_id_it_was_stored_under(
    tmp_path: Path,
) -> None:
    """The invariant strictness buys: `checkpoint_id_for` round-trips a read."""
    origin = make_origin(tmp_path / "shared")
    checkpoint_id = origin.write_checkpoint(a_manifest(origin=origin.identity().origin_id))

    read = origin.read_checkpoint(checkpoint_id)
    assert checkpoint_id_for(read.manifest) == checkpoint_id


@pytest.mark.parametrize(
    "mutate",
    [
        pytest.param(
            lambda payload: payload.update(note="hand-added"), id="foreign-top-level-key"
        ),
        pytest.param(
            lambda payload: payload["scope"].reverse(), id="scope-out-of-order"
        ),
        pytest.param(
            lambda payload: payload["provenance"].reverse(),
            id="provenance-out-of-order",
        ),
        pytest.param(
            lambda payload: payload["provenance"][1]["units"][0][
                "substitutions"
            ].insert(0, {"family": "node", "from": "node-zz99", "to": "node-yy88"}),
            id="substitutions-out-of-order",
        ),
        pytest.param(
            lambda payload: payload["scope"].insert(0, "preferences"),
            id="one-scope-key-twice",
        ),
    ],
)
def test_a_manifest_this_build_would_not_have_written_is_a_structural_fault(
    mutate: Any,
) -> None:
    payload = manifest_to_json(a_manifest())
    mutate(payload)
    with pytest.raises(ValidationError):
        manifest_from_json(payload)


def test_a_provenance_entrys_units_are_ordered_by_family_and_id() -> None:
    payload = manifest_to_json(
        a_manifest(
            provenance=(
                ProvenanceEntry(
                    source="9" * 64,
                    kind="full",
                    units=(
                        UnitDisposition(
                            unit=UnitRef(family="goal", unit_id="target-1"),
                            disposition="retained",
                        ),
                        UnitDisposition(
                            unit=UnitRef(family="goal", unit_id="target-2"),
                            disposition="retained",
                        ),
                    ),
                ),
            )
        )
    )
    payload["provenance"][0]["units"].reverse()
    with pytest.raises(ValidationError):
        manifest_from_json(payload)


@pytest.mark.parametrize(
    "mutate",
    [
        pytest.param(
            lambda payload: payload["provenance"][1]["units"][0]["substitutions"][
                0
            ].update(family=None),
            id="null-substitution-family",
        ),
        pytest.param(
            lambda payload: payload["provenance"][1]["units"][0]["substitutions"][
                0
            ].update(**{"from": None}),
            id="null-substitution-from",
        ),
        pytest.param(
            lambda payload: payload["provenance"][1]["units"][0]["removals"][0].update(
                id=None
            ),
            id="null-removal-id",
        ),
        pytest.param(
            lambda payload: payload["provenance"][1]["units"][0]["removals"][0].update(
                id=7
            ),
            id="numeric-removal-id",
        ),
        pytest.param(
            lambda payload: payload["provenance"][1]["units"][0].update(family=None),
            id="null-disposition-family",
        ),
    ],
)
def test_an_ill_typed_identity_event_field_is_a_structural_fault(mutate: Any) -> None:
    """An ill-typed field is refused before it can reach an ordering comparison."""
    payload = manifest_to_json(a_manifest())
    mutate(payload)
    with pytest.raises(ValidationError):
        manifest_from_json(payload)


# --- bytes the decoder accepts that the codec does not keep ----------------


def _escaped(payload: Any) -> bytes:
    """``payload`` as JSON with every non-ASCII character escaped, so a lone
    surrogate is written as the escape a hand-made file would carry."""
    return json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("ascii")


def _lone_surrogate(where: str) -> dict[str, Any]:
    payload = manifest_to_json(a_manifest())
    if where == "collaborator_name":
        payload["collaborator_name"] = "\ud800"
    elif where == "origin":
        payload["origin"] = "origin-\ud800"
    elif where == "created_at":
        payload["created_at"] = "2026-09-27T10:11:12\udfff"
    elif where == "backend":
        payload["created_with"]["backend"] = "0.1.\ud800"
    elif where == "database_hash":
        payload["database"]["hash"] = "\ud800" * 64
    elif where == "settings_value":
        payload["settings"]["research_context"]["research_question"] = "Why \ud800?"
    elif where == "substitution":
        payload["provenance"][1]["units"][0]["substitutions"][0]["to"] = "node-\ud800"
    elif where == "family":
        payload["settings"] = {"\ud800": {}}
    elif where == "scope_key":
        payload["scope"] = ["preferences", "\ud800"]
    elif where == "provenance_kind":
        payload["provenance"][0]["kind"] = "\ud800"
    elif where == "disposition":
        payload["provenance"][1]["units"][0]["disposition"] = "\ud800"
    elif where == "removal_decision":
        payload["provenance"][1]["units"][0]["removals"][0]["decision"] = "\ud800"
    else:
        raise AssertionError(where)
    return payload


def test_the_escaped_form_of_a_valid_manifest_parses() -> None:
    """The control for the cases below: escaping alone changes nothing in a
    manifest that holds no character outside ASCII, whose escaped form is its
    canonical bytes."""
    payload = manifest_to_json(a_manifest())
    raw = _escaped(payload)
    assert raw == canonical_json(payload)
    assert parse_checkpoint(object_hash(raw), raw) == manifest_from_json(payload)


# --- bytes that decode to a manifest but are not its encoding ---------------


def _stored(origin: OriginStore, raw: bytes) -> str:
    """``raw`` written into ``origin`` as a checkpoint's manifest under the hash
    of its own bytes, beside the database it names, so classification reaches
    the manifest's bytes and not an absent database: its id."""
    return checkpoint_lab.put(origin, raw=raw, database=_DATABASE)


def _ours(
    origin: OriginStore, scope: tuple[str, ...] = ("preferences", "user_notes"), **overrides: Any
) -> dict[str, Any]:
    """A manifest of ``origin``'s under ``scope``, carrying the settings
    families the scope carries, in its on-disk shape."""
    settings = {
        family: payload
        for family, payload in a_manifest().settings.items()
        if family == "research_context" or "preferences" in scope
    }
    return manifest_to_json(
        a_manifest(origin=origin.identity().origin_id, scope=scope, settings=settings, **overrides)
    )


def _indented(payload: dict[str, Any]) -> bytes:
    return json.dumps(payload, sort_keys=True, indent=2, ensure_ascii=False).encode("utf-8")


def _keys_reversed(payload: dict[str, Any]) -> bytes:
    reordered = dict(reversed(list(payload.items())))
    return json.dumps(reordered, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def _a_key_twice(payload: dict[str, Any]) -> bytes:
    """The canonical bytes with the `origin` key written once more ahead of
    them, holding the same value, which the decoder takes as one key."""
    canonical = canonical_json(payload)
    return b'{"origin":' + json.dumps(payload["origin"]).encode("utf-8") + b"," + canonical[1:]


def _escaped_outside_ascii(payload: dict[str, Any]) -> bytes:
    payload = dict(payload, collaborator_name="Zoë")
    return _escaped(payload)


@pytest.mark.parametrize(
    "encode",
    [_indented, _keys_reversed, _a_key_twice, _escaped_outside_ascii],
    ids=["indented", "keys-reversed", "a-key-twice", "escaped-outside-ascii"],
)
def test_bytes_that_are_not_the_canonical_encoding_of_their_manifest_are_invalid(
    tmp_path: Path, encode: Any
) -> None:
    """A manifest's canonical bytes are its identity: bytes that decode to a
    manifest the build would write, but are not what it writes, are no
    checkpoint of this format, under whatever name they hash to."""
    origin = make_origin(tmp_path / "shared")
    raw = encode(_ours(origin))
    assert raw != canonical_json(json.loads(raw))
    checkpoint_id = _stored(origin, raw)
    with pytest.raises(CheckpointInvalidError, match="not the canonical encoding"):
        parse_checkpoint(checkpoint_id, raw)

    arrival = classify_checkpoint(origin, checkpoint_id)
    assert arrival.state == "invalid"
    assert "not the canonical encoding" in arrival.detail


def test_the_canonical_bytes_of_a_manifest_are_read(tmp_path: Path) -> None:
    """The same manifests written as the encoder writes them, one holding a
    character outside ASCII among them, read and classify `complete`."""
    for overrides in ({}, {"collaborator_name": "Zoë"}):
        origin = make_origin(tmp_path / str(len(overrides)))
        raw = canonical_json(_ours(origin, **overrides))
        checkpoint_id = _stored(origin, raw)
        assert manifest_bytes(parse_checkpoint(checkpoint_id, raw)) == raw
        assert classify_checkpoint(origin, checkpoint_id).state == "complete"


# --- the settings families a scope carries ----------------------------------


@pytest.mark.parametrize(
    ("scope", "dropped"),
    [
        ((), "research_context"),
        (("preferences", "user_notes"), "research_context"),
        (("preferences", "user_notes"), "operational_preferences"),
    ],
    ids=[
        "no-scope-no-research-context",
        "preferences-no-research-context",
        "preferences-no-preferences",
    ],
)
def test_a_manifest_without_a_settings_family_its_scope_carries_is_invalid(
    tmp_path: Path, scope: tuple[str, ...], dropped: str
) -> None:
    """`research_context` is carried by every scope and
    `operational_preferences` by one holding `preferences`: a manifest lacking
    either where its scope carries it is a structural fault."""
    origin = make_origin(tmp_path / "shared")
    payload = _ours(origin, scope=scope)
    del payload["settings"][dropped]
    raw = canonical_json(payload)
    checkpoint_id = _stored(origin, raw)
    with pytest.raises(CheckpointInvalidError, match=f"lack the {dropped} family"):
        parse_checkpoint(checkpoint_id, raw)
    assert classify_checkpoint(origin, checkpoint_id).state == "invalid"


def test_a_manifest_whose_scope_does_not_carry_preferences_is_read_without_them(
    tmp_path: Path,
) -> None:
    origin = make_origin(tmp_path / "shared")
    payload = _ours(origin, scope=("user_notes",))
    assert sorted(payload["settings"]) == ["research_context"]
    raw = canonical_json(payload)
    checkpoint_id = _stored(origin, raw)
    assert sorted(parse_checkpoint(checkpoint_id, raw).settings) == ["research_context"]
    assert classify_checkpoint(origin, checkpoint_id).state == "complete"


@pytest.mark.parametrize(
    "scope",
    [
        (),
        ("preferences",),
        (
            "bookkeeping",
            "main_agent",
            "preferences",
            "presentation",
            "restricted_literature",
            "user_notes",
        ),
    ],
    ids=["no-scope", "preferences", "every-key"],
)
def test_a_push_of_an_empty_project_writes_a_manifest_this_build_reads(
    tmp_path: Path, scope: tuple[str, ...]
) -> None:
    """A capture writes the settings families its scope carries, an empty
    project's among them, so its manifest decodes, re-encodes to its own bytes
    and classifies `complete`."""
    from install_lab import Share

    share = Share(tmp_path, audience="personal")
    checkpoint_id = share.push(share.workspace("empty"), scope)
    raw = share.origin.checkpoint_path(checkpoint_id).read_bytes()
    manifest = parse_checkpoint(checkpoint_id, raw)
    assert manifest_bytes(manifest) == raw
    assert "research_context" in manifest.settings
    assert ("operational_preferences" in manifest.settings) == ("preferences" in scope)
    assert classify_checkpoint(OriginStore(share.origin.root), checkpoint_id).state == "complete"


@pytest.mark.parametrize(
    "where",
    [
        "collaborator_name",
        "origin",
        "created_at",
        "backend",
        "database_hash",
        "settings_value",
        "substitution",
        "family",
        "scope_key",
        "provenance_kind",
        "disposition",
        "removal_decision",
    ],
)
def test_a_manifest_holding_a_lone_surrogate_is_ill_typed_and_invalid(
    tmp_path: Path, where: str
) -> None:
    """Text that does not encode as UTF-8 is a required key ill-typed: the
    checkpoint is `invalid`, and a detail naming it is itself text."""
    raw = _escaped(_lone_surrogate(where))
    checkpoint_id = object_hash(raw)
    with pytest.raises(CheckpointInvalidError):
        parse_checkpoint(checkpoint_id, raw)

    origin = make_origin(tmp_path / "shared")
    checkpoint_lab.put(origin, raw=raw)
    arrival = classify_checkpoint(origin, checkpoint_id)
    assert arrival.state == "invalid"
    arrival.detail.encode("utf-8")


@pytest.mark.parametrize(
    "raw",
    [b"[" * 100_000 + b"]" * 100_000, b'{"a":' * 50_000 + b"1" + b"}" * 50_000],
    ids=["deep-array", "deep-object"],
)
def test_a_manifest_nested_too_deep_to_decode_does_not_parse(tmp_path: Path, raw: bytes) -> None:
    checkpoint_id = object_hash(raw)
    with pytest.raises(CheckpointInvalidError, match="does not parse"):
        parse_checkpoint(checkpoint_id, raw)

    origin = make_origin(tmp_path / "shared")
    checkpoint_lab.put(origin, raw=raw)
    assert classify_checkpoint(origin, checkpoint_id).state == "invalid"


def test_a_later_format_with_a_lone_surrogate_stays_unsupported(tmp_path: Path) -> None:
    """A version above this build's is `unsupported` before any field is read,
    as it is with a field of any other type: this build cannot judge it."""
    payload = _lone_surrogate("collaborator_name")
    payload["format_version"] = SHARING_FORMAT_VERSION + 98
    raw = _escaped(payload)
    checkpoint_id = object_hash(raw)
    with pytest.raises(CheckpointUnsupportedError):
        parse_checkpoint(checkpoint_id, raw)
    origin = make_origin(tmp_path / "shared")
    checkpoint_lab.put(origin, raw=raw)
    assert classify_checkpoint(origin, checkpoint_id).state == "unsupported"


#: A manifest that names what this build does not know, each one way.
_BEYOND_THIS_BUILD = {
    "a-later-format": lambda payload: payload.update(format_version=SHARING_FORMAT_VERSION + 1),
    "an-unknown-scope-key": lambda payload: payload["scope"].append("telemetry"),
    "an-unknown-settings-family": lambda payload: payload["settings"].update(sketchbook={}),
    "an-unknown-provenance-kind": lambda payload: payload["provenance"][0].update(kind="partial"),
    "a-schema-above-this-builds": lambda payload: payload["database"].update(
        schema_version=SCHEMA_VERSION + 1
    ),
}


@pytest.mark.parametrize(
    "encode", [_indented, _keys_reversed], ids=["indented", "keys-reversed"]
)
@pytest.mark.parametrize("beyond", sorted(_BEYOND_THIS_BUILD))
def test_a_manifest_this_build_cannot_read_in_full_is_unsupported_whatever_its_bytes(
    tmp_path: Path, beyond: str, encode: Any
) -> None:
    """Unsupported semantics take precedence over the canonical form of the
    manifest's bytes: a later build's manifest, stored in bytes this build would
    not write, under the hash of those bytes, is `unsupported`, not `invalid`."""
    origin = make_origin(tmp_path / "shared")
    payload = _ours(origin)
    _BEYOND_THIS_BUILD[beyond](payload)
    raw = encode(payload)
    assert raw != canonical_json(json.loads(raw))
    checkpoint_id = _stored(origin, raw)
    with pytest.raises(CheckpointUnsupportedError):
        parse_checkpoint(checkpoint_id, raw)

    assert classify_checkpoint(origin, checkpoint_id).state == "unsupported"


# --- the fleet review's hostile inputs (F5) ---------------------------------


_UNPRIVILEGED = pytest.mark.skipif(
    hasattr(os, "geteuid") and os.geteuid() == 0,
    reason="a permission fault needs an unprivileged user",
)


@pytest.mark.parametrize(
    "label", ["Group \ud800", "\udcff", 17], ids=["lone-surrogate", "escaped-byte", "not-a-string"]
)
def test_creating_an_origin_whose_label_is_not_text_touches_nothing(
    tmp_path: Path, label: Any
) -> None:
    """The label is checked with every other input before the folder is
    touched, so a refusal leaves no `checkpoints/` or `objects/` behind
    (library-018)."""
    folder = tmp_path / "shared"
    with pytest.raises(ValidationError):
        OriginStore.create(folder, label=label, audience="personal")
    assert not folder.exists()


@_UNPRIVILEGED
def test_an_origin_folder_that_cannot_be_read_is_unavailable(tmp_path: Path) -> None:
    """A folder whose origin file cannot even be stat'ed does not resolve; it
    is an unavailable origin, never a raw permission error (library-034)."""
    origin = make_origin(tmp_path / "shared")
    os.chmod(origin.root, 0)
    try:
        with pytest.raises(OriginUnavailableError):
            origin.write_object(b"unit bytes")
        with pytest.raises(OriginUnavailableError):
            origin.list_checkpoint_ids()
    finally:
        os.chmod(origin.root, 0o700)


def test_a_checkpoint_file_that_does_not_hold_the_manifests_bytes_is_written_over(
    tmp_path: Path,
) -> None:
    """A file under the checkpoint's id whose bytes are not the manifest's is
    not that checkpoint (library-015, sharing.md § Write order)."""
    origin = make_origin(tmp_path / "shared")
    manifest = a_manifest(origin=origin.identity().origin_id)
    path = origin.checkpoint_path(checkpoint_id_for(manifest))
    path.parent.mkdir(parents=True, exist_ok=True)
    torn = manifest_bytes(manifest)[: len(manifest_bytes(manifest)) // 2]
    path.write_bytes(torn)

    assert origin.write_checkpoint(manifest) == checkpoint_id_for(manifest)

    assert path.read_bytes() == manifest_bytes(manifest)
    assert OriginStore(origin.root).read_checkpoint(checkpoint_id_for(manifest)).manifest
    assert not list(origin.root.rglob("*.tmp"))


def test_a_checkpoint_file_holding_the_manifest_is_left_and_its_directory_fsynced(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A resumed step 4 finds its manifest in place: nothing is rewritten, and
    its directory is fsynced so the entry is durable before `published`."""
    from openphysics.sharing import origin as origin_module

    origin = make_origin(tmp_path / "shared")
    manifest = a_manifest(origin=origin.identity().origin_id)
    checkpoint_id = origin.write_checkpoint(manifest)
    path = origin.checkpoint_path(checkpoint_id)
    os.utime(path, ns=(1_000_000_000, 1_000_000_000))
    fsynced: list[Path] = []
    real = origin_module._fsync_directory
    monkeypatch.setattr(
        origin_module, "_fsync_directory", lambda directory: (fsynced.append(Path(directory)), real(directory))
    )
    replaced: list[Any] = []
    real_replace = os.replace
    monkeypatch.setattr(
        origin_module.os, "replace", lambda *args: (replaced.append(args), real_replace(*args))
    )

    assert origin.write_checkpoint(manifest) == checkpoint_id

    assert fsynced == [path.parent]
    assert replaced == []
    assert path.stat().st_mtime_ns == 1_000_000_000


def test_a_rewrite_between_an_objects_read_and_any_later_stat_is_not_remembered(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`read_object` remembers the signature of the file whose bytes it hashed,
    taken before the read, so a transport rewriting the object just after
    leaves nothing verified at the torn file's signature (library-027)."""
    origin = make_origin(tmp_path / "shared")
    payload = b"unit bytes " * 20
    name = origin.write_object(payload)
    path = origin.object_path(name)
    record = tmp_path / "cache" / "verified-objects.jsonl"
    reader = OriginStore(origin.root, verified=record)

    class Tearing:
        def __init__(self, handle: Any) -> None:
            self._handle = handle

        def __getattr__(self, attribute: str) -> Any:
            return getattr(self._handle, attribute)

        def __enter__(self) -> Tearing:
            self._handle.__enter__()
            return self

        def __exit__(self, *exc: Any) -> None:
            self._handle.__exit__(*exc)

        def read(self, *args: Any) -> bytes:
            data = self._handle.read(*args)
            # The transport truncates and rewrites the object in place.
            with open(path, "r+b") as writer:
                writer.truncate(len(payload) // 2)
            os.utime(path, ns=(2_000_000_000, 2_000_000_000))
            return data

    wrap_reads(monkeypatch, path, Tearing)
    assert reader.read_object(name) == payload
    monkeypatch.undo()

    assert reader.verify_object_bytes(name) is False
    assert reader.verify_object(name) is False
    reader.flush_verified()
    assert OriginStore(origin.root, verified=record).verify_object(name) is False


def test_a_rewrite_after_an_object_is_placed_is_not_remembered(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`write_object` remembers the copy's own signature, taken before it is
    placed, not whatever sits at the path afterwards (library-027)."""
    from openphysics.sharing import origin as origin_module

    origin = make_origin(tmp_path / "shared")
    payload = b"unit bytes " * 20
    name = object_hash(payload)
    path = origin.object_path(name)
    real = origin_module._fsync_directory

    def tear_then_fsync(directory: Any) -> None:
        if path.exists():
            path.write_bytes(payload[: len(payload) // 2])
            os.utime(path, ns=(2_000_000_000, 2_000_000_000))
        real(directory)

    monkeypatch.setattr(origin_module, "_fsync_directory", tear_then_fsync)
    assert origin.write_object(payload) == name
    monkeypatch.undo()

    assert origin.verify_object_bytes(name) is False
    assert origin.verify_object(name) is False


def test_a_temporary_copy_whose_write_fails_is_removed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A copy is tracked before it is created, so one whose write fails part way
    — the disk full, the folder gone — is removed with the batch (library-030)."""
    import builtins
    import errno

    from openphysics.sharing import origin as origin_module

    origin = make_origin(tmp_path / "shared")
    real_open = builtins.open
    big = b"x" * 4096

    class Filling:
        def __init__(self, handle: Any) -> None:
            self._handle = handle

        def __enter__(self) -> Filling:
            return self

        def __exit__(self, *exc: Any) -> None:
            self._handle.close()

        def write(self, data: bytes) -> int:
            self._handle.write(data[:1024])
            self._handle.flush()
            raise OSError(errno.ENOSPC, "No space left on device")

    def filling_open(file: Any, mode: str = "r", *args: Any, **kwargs: Any) -> Any:
        handle = real_open(file, mode, *args, **kwargs)
        if mode == "wb" and str(file).endswith(".tmp") and Path(file).name.startswith(
            f".{object_hash(big)}"
        ):
            return Filling(handle)
        return handle

    monkeypatch.setattr(origin_module, "open", filling_open, raising=False)
    with pytest.raises(OSError):
        origin.write_objects([b"small one", big])
    monkeypatch.undo()

    assert not list(origin.root.rglob("*.tmp"))


@pytest.mark.parametrize("notes", ["a directory", "a file", "one that cannot be opened"])
def test_the_owner_removes_its_own_copies_of_a_checkpoints_database_manifest_and_note(
    tmp_path: Path, notes: str
) -> None:
    """Given a checkpoint's id, `remove_temporaries` removes its owner's copies
    of the database, the manifest and the note, and leaves another owner's and
    a randomly named one of each; a `notes/` that is a file or cannot be
    opened is passed over (library-037)."""
    if notes == "one that cannot be opened" and (
        sys.platform == "win32" or (hasattr(os, "geteuid") and os.geteuid() == 0)
    ):
        pytest.skip("needs a file mode the reading user cannot bypass")
    origin = make_origin(tmp_path / "shared")
    checkpoint_id = "c" * 64
    mine, other, random = "push-00000000000000aa", "push-00000000000000bb", "0123abcd"
    directory = origin.root / "checkpoints" / checkpoint_id
    directory.mkdir()
    notes_directory = origin.root / "notes"
    copies: dict[str, list[Path]] = {}
    for owner in (mine, other, random):
        copies[owner] = [
            directory / f".database.db.xz.{owner}.tmp",
            directory / f".checkpoint.json.{owner}.tmp",
        ]
    if notes == "a file":
        notes_directory.write_bytes(b"not a directory")
    else:
        notes_directory.mkdir()
        for owner in (mine, other, random):
            copies[owner].append(notes_directory / f".{checkpoint_id}.json.{owner}.tmp")
    for paths in copies.values():
        for path in paths:
            path.write_bytes(b"a copy")

    if notes == "one that cannot be opened":
        notes_directory.chmod(0)
        try:
            origin.remove_temporaries((), owner=mine, checkpoint_id=checkpoint_id)
        finally:
            notes_directory.chmod(0o700)
        assert not any(path.exists() for path in copies[mine][:2])
    else:
        origin.remove_temporaries((), owner=mine, checkpoint_id=checkpoint_id)
        assert not any(path.exists() for path in copies[mine])
    assert all(path.is_file() for path in (*copies[other], *copies[random]))


def test_write_objects_names_each_copy_for_its_owner_and_the_owner_removes_its_own(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A Push's copies are `.<hash>.<attempt_id>.tmp`, so its resumption finds
    what a stopped process left; another attempt's copies stay (library-029)."""
    origin = make_origin(tmp_path / "shared")
    mine_attempt, other_attempt = "push-00000000000000aa", "push-00000000000000bb"
    names = [object_hash(payload) for payload in (b"one", b"two")]
    for name in names:
        directory = origin.object_path(name).parent
        directory.mkdir(parents=True, exist_ok=True)
        (directory / f".{name}.{mine_attempt}.tmp").write_bytes(b"left by a stopped run")
        (directory / f".{name}.{other_attempt}.tmp").write_bytes(b"a Push still writing")

    origin.remove_temporaries(names, owner=mine_attempt)

    left = sorted(path.name for path in origin.root.rglob("*.tmp"))
    assert left == sorted(f".{name}.{other_attempt}.tmp" for name in names)

    placed: list[str] = []
    real_place = OriginStore._place

    def place(self: OriginStore, temporary: Path, path: Path) -> None:
        placed.append(temporary.name)
        real_place(self, temporary, path)

    monkeypatch.setattr(OriginStore, "_place", place)
    assert origin.write_objects([b"one", b"two"], owner=mine_attempt) == tuple(names)
    assert sorted(placed) == sorted(f".{name}.{mine_attempt}.tmp" for name in names)


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="a named pipe needs POSIX")
def test_a_pipe_under_the_origin_files_name_is_an_unavailable_origin_at_once(
    tmp_path: Path,
) -> None:
    """The origin file is read only where it is a regular file (review S2)."""
    origin = make_origin(tmp_path / "shared")
    (origin.root / ORIGIN_FILE_NAME).unlink()
    named_pipe(origin.root / ORIGIN_FILE_NAME)
    with pytest.raises(OriginUnavailableError):
        returns_within(5, origin.identity)


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="a named pipe needs POSIX")
@pytest.mark.parametrize("entry", ["pipe", "device", "directory"])
def test_an_object_name_holding_what_is_not_a_regular_file_is_never_read(
    tmp_path: Path, entry: str, request: pytest.FixtureRequest
) -> None:
    """Neither a pipe nor a device is waited on: each is an object that cannot
    be read, which classification answers as such and a read refuses as an
    unavailable origin naming it (review S2; review r2 S4)."""
    origin = make_origin(tmp_path / "shared")
    name = object_hash(b"unit bytes")
    path = origin.object_path(name)
    path.parent.mkdir(parents=True, exist_ok=True)
    if entry == "pipe":
        named_pipe(path)
    elif entry == "device":
        path.symlink_to(request.getfixturevalue("silent_device"))
    else:
        path.mkdir()

    assert returns_within(5, lambda: origin.check_object(name)) == (False, None)
    assert returns_within(5, lambda: origin.verify_object_bytes(name)) is False
    for read in (origin.read_object, origin.has_object):
        with pytest.raises(OriginUnavailableError, match=name):
            returns_within(5, lambda: read(name))


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="a named pipe needs POSIX")
def test_a_pipe_under_a_checkpoints_name_is_never_read(tmp_path: Path) -> None:
    """A pipe where a manifest belongs is not that checkpoint: it is not read,
    a note is not set on it, and the manifest is written over it (review S2)."""
    origin = make_origin(tmp_path / "shared")
    manifest = a_manifest(origin=origin.identity().origin_id)
    checkpoint_id = checkpoint_id_for(manifest)
    path = origin.checkpoint_path(checkpoint_id)
    path.parent.mkdir(parents=True)
    named_pipe(path)

    with pytest.raises(OriginUnavailableError, match=checkpoint_id):
        returns_within(5, lambda: origin.read_checkpoint(checkpoint_id))
    with pytest.raises(NotFoundError):
        returns_within(
            5, lambda: origin.set_note(checkpoint_id, collaborator_name="Ada", label="x")
        )
    assert returns_within(5, lambda: origin.write_checkpoint(manifest)) == checkpoint_id
    # Read behind the deadline too: the path held a pipe.
    assert returns_within(5, path.read_bytes) == manifest_bytes(manifest)


class _Unsized(io.BytesIO):
    """A file whose bytes are not the size its descriptor would report."""


@pytest.mark.parametrize("reported", [0, 5, 20])
def test_a_file_that_yields_other_than_the_size_it_reports_is_still_changing(
    reported: int,
) -> None:
    """The file `open_regular` returns yields at most the size its descriptor
    reported and reads one byte past it to tell whether the file ends there; a
    file that yields fewer bytes or more is still changing, whoever reads it —
    whole, in chunks, or streamed into a digest (sharing.md § Arrival states;
    review r2 B1)."""
    import hashlib

    from openphysics.sharing import origin as origin_module

    reads = {
        "whole": lambda sized: sized.read(),
        "chunks": lambda sized: [sized.read(3) for _ in range(12)],
        "digest": lambda sized: hashlib.file_digest(sized, "sha256"),
    }
    for how, read in reads.items():
        underneath = _Unsized(b"x" * 10)
        sized = origin_module._Sized(underneath, reported, "a-file")
        with pytest.raises(OSError, match="other than the size it reports"):
            read(sized)
        assert underneath.tell() <= reported + 1, how
    exact = origin_module._Sized(_Unsized(b"x" * 10), 10, "a-file")
    assert exact.read() == b"x" * 10


#: Two small kernel files, one for each name linked in a test, so that a spy
#: on one is not counting reads of the other.
_PROCFS = Path("/proc/self/maps")
_PROCFS_OTHER = Path("/proc/self/status")


@pytest.mark.skipif(
    not (_PROCFS.is_file() and _PROCFS_OTHER.is_file()), reason="needs procfs files"
)
def test_a_procfs_file_under_an_origins_names_is_read_no_further_than_its_size(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A kernel file reports size 0 and yields more: under an object's, a
    checkpoint's or the origin file's name it is read one byte past its size and
    no further, and refused as a file still changing (review r2 B1). The small
    `/proc/self/maps` and `/proc/self/status` stand in for an endless one."""
    origin = make_origin(tmp_path / "shared")
    manifest = a_manifest(origin=origin.identity().origin_id)
    checkpoint_id = checkpoint_id_for(manifest)
    name = object_hash(b"unit bytes")
    links = {
        "object": origin.object_path(name),
        "checkpoint": origin.checkpoint_path(checkpoint_id),
    }
    for link in links.values():
        link.parent.mkdir(parents=True, exist_ok=True)
    links["object"].symlink_to(_PROCFS)
    links["checkpoint"].symlink_to(_PROCFS_OTHER)
    reads = {kind: counting_reads(monkeypatch, link) for kind, link in links.items()}

    assert origin.check_object(name) == (False, None)
    assert origin.verify_object_bytes(name) is False
    with pytest.raises(OriginUnavailableError, match="other than the size it reports"):
        origin.read_object(name)
    with pytest.raises(OriginUnavailableError, match="other than the size it reports"):
        origin.read_checkpoint(checkpoint_id)
    assert origin.write_checkpoint(manifest) == checkpoint_id

    assert reads["object"].opens == 3 and reads["object"].total <= 3
    assert reads["checkpoint"].opens == 2 and reads["checkpoint"].total <= 2
    assert links["checkpoint"].read_bytes() == manifest_bytes(manifest)

    identity_file = origin.root / ORIGIN_FILE_NAME
    identity_file.unlink()
    identity_file.symlink_to(_PROCFS)
    spied = counting_reads(monkeypatch, identity_file)
    with pytest.raises(OriginUnavailableError, match="other than the size it reports"):
        origin.identity()
    assert spied.opens == 1 and spied.total <= 1


@_UNPRIVILEGED
def test_every_failed_read_of_an_origin_file_is_an_unavailable_origin_naming_it(
    tmp_path: Path,
) -> None:
    """A read that fails for another reason than the file's absence raises
    `OriginUnavailableError` with the path and the system's reason; an absent
    file is `NotFoundError`, or `False` from `has_object` (sharing.md
    § origin.py; review r2 S4)."""
    origin = make_origin(tmp_path / "shared")
    manifest = a_manifest(origin=origin.identity().origin_id)
    checkpoint_id = origin.write_checkpoint(manifest)
    name = origin.write_object(b"unit bytes")
    absent = object_hash(b"never written")

    assert origin.has_object(absent) is False
    with pytest.raises(NotFoundError):
        origin.read_object(absent)
    with pytest.raises(NotFoundError):
        origin.read_checkpoint("f" * 64)

    locked = [origin.object_path(name), origin.checkpoint_path(checkpoint_id)]
    for path in locked:
        path.chmod(0)
    directory = origin.object_path(name).parent
    try:
        with pytest.raises(OriginUnavailableError, match="Permission denied") as caught:
            origin.read_object(name)
        assert str(origin.object_path(name)) in str(caught.value)
        # An unavailable origin, and the OSError a reader of files answers as
        # an availability condition.
        assert isinstance(caught.value, OriginFileUnreadableError)
        assert isinstance(caught.value, OSError)
        with pytest.raises(OriginUnavailableError, match="Permission denied") as caught:
            origin.read_checkpoint(checkpoint_id)
        assert str(origin.checkpoint_path(checkpoint_id)) in str(caught.value)
        directory.chmod(0)
        with pytest.raises(OriginUnavailableError, match="Permission denied"):
            origin.has_object(name)
    finally:
        directory.chmod(0o700)
        for path in locked:
            path.chmod(0o600)

    # A folder that does not resolve is the origin unavailable, and no OSError.
    shutil.rmtree(origin.root)
    with pytest.raises(OriginUnavailableError) as caught:
        origin.read_checkpoint(checkpoint_id)
    assert not isinstance(caught.value, OSError)


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="a named pipe needs POSIX")
def test_a_reader_left_waiting_on_a_pipe_is_released_when_its_deadline_passes(
    tmp_path: Path,
) -> None:
    """The tests' deadline releases what it timed out on, so no thread stays
    blocked on a pipe for the rest of the worker (review r2 N3)."""
    import threading

    path = named_pipe(tmp_path / "pipe")
    with pytest.raises(pytest.fail.Exception, match="did not return"):
        returns_within(0.5, path.read_bytes)
    assert not [
        thread
        for thread in threading.enumerate()
        if thread.name == "returns_within" and thread.is_alive()
    ]


# --- a settings leaf nested past the bound -------------------------------------


#: The settings leaves whose field list admits arbitrary JSON, each with the
#: type its value takes.
_ARBITRARY_LEAVES = {
    ("research_context", "conventions"): "list",
    ("operational_preferences", "staff"): "list",
    ("operational_preferences", "workflow"): "object",
    ("operational_preferences", "digester"): "object",
    ("operational_preferences", "curator"): "object",
    ("operational_preferences", "summaries"): "object",
    ("operational_preferences", "search_weights"): "object",
}


def _nested(kind: str, levels: int) -> Any:
    """A list or an object nested ``levels`` levels deep, built level by level,
    a scalar at its deepest level."""
    value: Any = {"deepest": 1} if kind == "object" else ["deepest"]
    for _ in range(levels - 1):
        value = {"deeper": value} if kind == "object" else [value]
    return value


def _with_leaf(origin: OriginStore, family: str, leaf: str, value: Any) -> tuple[str, bytes]:
    """A stored manifest of ``origin``'s whose ``family`` settings carry
    ``value`` at ``leaf``: its id and its bytes."""
    payload = _ours(origin)
    payload["settings"][family][leaf] = value
    raw = canonical_json(payload)
    return _stored(origin, raw), raw


@pytest.mark.parametrize(
    ("family", "leaf"),
    sorted(_ARBITRARY_LEAVES),
    ids=[f"{family}.{leaf}" for family, leaf in sorted(_ARBITRARY_LEAVES)],
)
def test_a_settings_leaf_nested_past_the_bound_makes_its_manifest_invalid(
    tmp_path: Path, family: str, leaf: str
) -> None:
    """A leaf is checked against its family's field list where the manifest is
    decoded: at 100 levels the manifest reads `complete`; at 101, and at 9,000,
    which the decoder still reads, it is `invalid`, its detail naming the
    family, the leaf and the bound."""
    kind = _ARBITRARY_LEAVES[(family, leaf)]
    origin = make_origin(tmp_path / "shared")

    checkpoint_id, raw = _with_leaf(origin, family, leaf, _nested(kind, 100))
    assert manifest_bytes(parse_checkpoint(checkpoint_id, raw)) == raw
    assert classify_checkpoint(origin, checkpoint_id).state == "complete"

    refusal = f"{family}: '{leaf}' nests deeper than 100 levels."
    for levels in (101, 9_000):
        checkpoint_id, raw = _with_leaf(origin, family, leaf, _nested(kind, levels))
        with pytest.raises(CheckpointInvalidError) as refused:
            parse_checkpoint(checkpoint_id, raw)
        assert str(refused.value) == f"checkpoint {checkpoint_id} is malformed: {refusal}"
        arrival = classify_checkpoint(OriginStore(origin.root), checkpoint_id)
        assert (arrival.state, arrival.detail) == ("invalid", str(refused.value))


@pytest.mark.parametrize("writer", ["write_durably", "_create_durably"])
def test_failed_cleanup_preserves_the_original_write_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, writer: str,
) -> None:
    from openphysics.sharing import origin as origin_module

    failure = OSError("the write failed")

    def fail_open(*args, **kwargs):
        raise failure

    def fail_unlink(path, **kwargs):
        raise PermissionError("the temporary file could not be removed")

    monkeypatch.setattr(origin_module, "open", fail_open, raising=False)
    monkeypatch.setattr(Path, "unlink", fail_unlink)
    with pytest.raises(OSError) as exc:
        getattr(origin_module, writer)(tmp_path / "origin.json", b"data")
    assert exc.value is failure


def test_an_exclusive_publish_syncs_even_if_cleanup_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from openphysics.sharing import origin as origin_module

    path = tmp_path / "published"
    synced = []
    real_unlink = Path.unlink

    def refuse_temporary_cleanup(target: Path, *args, **kwargs):
        if target.suffix == ".tmp":
            raise PermissionError("cleanup refused")
        return real_unlink(target, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", refuse_temporary_cleanup)
    monkeypatch.setattr(origin_module, "_fsync_directory", synced.append)

    with pytest.raises(PermissionError, match="cleanup refused"):
        origin_module._create_durably(path, b"durable")
    assert path.read_bytes() == b"durable"
    assert synced == [tmp_path]
