"""Reading an origin: what is there, and how much of each checkpoint has arrived.

Folder-sharing software delivers a checkpoint's manifest, its database and the
file objects it names independently, and may deliver them in any order even
when the sender writes the manifest last. So the mere presence of a manifest
says nothing: discovery verifies the manifest against its own name, then the
database against the hash the manifest names, then every file object the
database names, and reports one of four states.

`complete` is the only installable one; a `complete` checkpoint whose database
is well-formed and settled but does not hash to its manifest's value carries
`database_modified`. `arriving` is the availability condition — a file that is
absent, an online-only placeholder, an interrupted read, an entry that is not a
regular file, or one whose bytes are still moving — or a local failure that met
the read of the checkpoint in this pass: a scratch copy that cannot be made,
written or opened, or SQLite failing on it for a reason of the machine's. It
never settles into `invalid` on its own. Only a regular file is read, and
nothing waits on anything else under a checkpoint's, a database's or an
object's name; no file is read past the size its descriptor reports, and one
that yields other than that size is still changing. `invalid` is a fault that
will not heal: a manifest whose
bytes do not hash to its name, a payload that does not parse, a database that
settled and is not well-formed, or an object that arrived whole with the wrong
digest and then held still. `unsupported` is a checkpoint this build cannot
interpret, which stays visible and is never installed.

Which file objects a checkpoint needs is read from its database, so
classification reads the database into a scratch copy — never opening it where
it lies in the origin — checks and converts it, reads its file and member rows
and its record directories' roots, checks that it holds nothing where a
checkpoint leaves it empty, and removes the copy. Cost is bounded from five
sides: each `OriginStore` remembers verified objects at `(hash, size, mtime_ns)`
and databases at their strong file keys — and a handle opened for a workspace
persists them, so a new process starts from them — and the objects each
verified database names; it keeps, and persists the same way, what it observed
of a database that does not verify at its strong file key, so a later handle
continues that database's settle window and reads one that settled well-formed
under another hash once at its key; a checkpoint that has once been `complete`
stays `complete` while its containing origin and source files hold; and a
manifest, an object or a database that classification found wrong is not read
again while its strong file key holds.

A checkpoint's note is no part of it, and classification never looks in
`notes/`. The watcher only needs to know that a note changed, so
`note_signatures` lists and stats the note files without reading one.

The sharing contract's Arrival states, Reading a checkpoint and Checkpoint notes
sections own these rules.
"""

from __future__ import annotations

import os
import shutil
import sqlite3
from stat import S_ISREG
import tempfile
import uuid
from collections.abc import Mapping
from dataclasses import replace
from datetime import datetime
from pathlib import Path

from ..common import utc_now
from ..errors import (
    CheckpointInvalidError,
    CheckpointUnsupportedError,
    NotFoundError,
)
from . import database, origin as origin_module
from .canonical import is_object_hash, require_object_hash
from .origin import (
    NOTES_DIRNAME,
    DatabaseObservation,
    DatabaseRead,
    OriginFileUnreadableError,
    OriginStore,
    open_regular,
    parse_checkpoint,
)
from .types import Arrival, CheckpointDatabase, Manifest, ObjectSignature, OriginIdentity


#: How long an object's ``(size, mtime_ns)`` must hold still before a wrong
#: digest is read as corruption rather than as a transfer in progress.
_ARRIVAL_SETTLE_SECONDS = 30

#: A classification's scratch copy of a database, in the handle's cache for the
#: origin: `.classify-<hex>/`, removed as the classification ends.
_SCRATCH_PREFIX = ".classify-"

#: What one pass found of each file object it checked, by object hash: whether
#: it verified, and where it did not, the signature at which it read whole with
#: the wrong digest (`OriginStore.check_object`'s answer).
_Checked = dict[str, tuple[bool, ObjectSignature | None]]


def classify_checkpoint(
    origin: OriginStore, checkpoint_id: str, *, previous: Arrival | None = None,
    refuse_unreadable: bool = False,
) -> Arrival:
    """Classify one checkpoint file, against the prior pass's classification.

    ``previous`` supplies both economies: a checkpoint it reports `complete` is
    `complete` still while its containing origin and source files hold, and the
    signatures it recorded carry each unverified
    object's first unchanged observation forward, which is where the settle
    window is measured from. A caller that passes none — `materialize` above
    all — gets the last classification this handle produced for the checkpoint,
    so an operation sees what the watcher's passes through the same handle have
    already established. What the classification verified is persisted where
    the handle keeps a record of it.

    ``refuse_unreadable`` preserves a database read failure's named refusal
    for operations, while ordinary discovery treats it as still arriving.
    """
    return _classify_checkpoint(
        origin, checkpoint_id, previous, {}, refuse_unreadable=refuse_unreadable
    )


def _classify_checkpoint(
    origin: OriginStore, checkpoint_id: str, previous: Arrival | None, checked: _Checked,
    *, identity: OriginIdentity | None = None, refuse_unreadable: bool = False,
) -> Arrival:
    """`classify_checkpoint` within a pass whose object answers are ``checked``."""
    name = require_object_hash(checkpoint_id, what="checkpoint id")
    source = origin.checkpoint_source_key(name, identity=identity)
    if previous is None:
        previous = origin.last_arrival(name)
    prior_source = origin.arrival_source(name)
    if previous is not None and previous.state == "complete":
        if prior_source == source:
            arrival = replace(previous, observed_at=utc_now())
            origin.note_arrival(arrival, source)
            return arrival
        if _same_checkpoint(origin, name, prior_source, source):
            # The rewritten database hashed to the manifest's record, whatever
            # the bytes before the rewrite were.
            arrival = replace(previous, observed_at=utc_now(), database_modified=False)
            origin.note_arrival(arrival, source)
            return arrival
    arrival = _classify(
        origin, name, previous, utc_now(), checked, source, refuse_unreadable
    )
    if origin.checkpoint_source_key(name) != source:
        arrival = Arrival(
            checkpoint_id=name,
            state="arriving",
            observed_at=arrival.observed_at,
            detail="the checkpoint's files changed while they were being read",
        )
    origin.note_arrival(arrival, source)
    origin.flush_verified()
    return arrival


def _same_checkpoint(
    origin: OriginStore, name: str, prior_source: tuple | None, source: tuple
) -> bool:
    """Whether a complete checkpoint's manifest and database, their file versions
    moved, still hold its bytes within the same containing origin.

    A sync service delivering a folder again rewrites files it has already
    delivered; the checkpoint is the one that was `complete` while the manifest
    hashes to its name and the database to `database.hash`.
    """
    if prior_source is None or prior_source[:3] != source[:3] or None in source[3:]:
        return False
    try:
        manifest = origin.read_checkpoint(name).manifest
    except (
        NotFoundError, OriginFileUnreadableError, CheckpointInvalidError,
        CheckpointUnsupportedError,
    ):
        return False
    return origin.verify_database_bytes(name, manifest.database)


def _classify(
    origin: OriginStore,
    name: str,
    previous: Arrival | None,
    observed_at: str,
    checked: _Checked,
    source: tuple,
    refuse_unreadable: bool,
) -> Arrival:
    """One pass over one checkpoint file."""
    path = origin.checkpoint_path(name)
    fault: tuple[str, str] | None = None
    try:
        with open_regular(path) as handle:
            read = os.fstat(handle.fileno())
            key = origin_module.file_key(read, handle.fileno())
            # A manifest whose own bytes decided its state decides it again
            # without being read while its file holds (sharing.md § discovery.py).
            fault = origin.manifest_fault(name, key)
            if fault is None:
                raw = handle.read()
                if origin_module.file_key(os.fstat(handle.fileno()), handle.fileno()) != key:
                    raise OSError("manifest changed while its bytes were read")
    except FileNotFoundError as exc:
        raise NotFoundError(
            f"checkpoint {name} is not in the origin at {origin.root}"
        ) from exc
    except OSError as exc:
        return Arrival(
            checkpoint_id=name,
            state="arriving",
            detail=f"the manifest cannot be read yet: {exc}",
            observed_at=observed_at,
        )
    if fault is not None:
        state, detail = fault
        return Arrival(
            checkpoint_id=name,
            state=state,  # type: ignore[arg-type]
            detail=detail,
            observed_at=observed_at,
        )

    try:
        manifest = parse_checkpoint(name, raw)
        origin.require_checkpoint_origin(manifest)
    except CheckpointUnsupportedError as exc:
        origin.note_manifest_fault(name, key, "unsupported", str(exc))
        return Arrival(
            checkpoint_id=name,
            state="unsupported",
            detail=str(exc),
            observed_at=observed_at,
        )
    except CheckpointInvalidError as exc:
        origin.note_manifest_fault(name, key, "invalid", str(exc))
        return Arrival(
            checkpoint_id=name, state="invalid", detail=str(exc), observed_at=observed_at
        )

    return _classify_database(
        origin, name, manifest, previous, observed_at, checked, source, refuse_unreadable
    )


def _classify_database(
    origin: OriginStore,
    name: str,
    manifest: Manifest,
    previous: Arrival | None,
    observed_at: str,
    checked: _Checked,
    source: tuple,
    refuse_unreadable: bool,
) -> Arrival:
    """The checkpoint's state from its database and the file objects it names,
    its manifest having verified and parsed.

    The file objects alone settle a checkpoint into `invalid`. A database that
    read well-formed under another hash has its dated signature carried in an
    `arriving` checkpoint's `unverified` beside the objects', so the next pass
    dates it from the same moment and it keeps `database_modified`.
    """
    record = manifest.database
    names = origin.database_objects(name, record)
    database_signature: ObjectSignature | None = None
    if names is None:
        fault = origin.database_fault(name)
        if fault is not None:
            state, detail = fault
            return Arrival(
                checkpoint_id=name,
                state=state,  # type: ignore[arg-type]
                detail=detail,
                observed_at=observed_at,
            )
        try:
            read = _read_database(
                origin, name, manifest, previous, observed_at, source, refuse_unreadable
            )
        except CheckpointUnsupportedError as exc:
            return Arrival(
                checkpoint_id=name, state="unsupported", detail=str(exc), observed_at=observed_at
            )
        if isinstance(read, Arrival):
            return read
        names, database_signature = read
    modified = database_signature is not None
    missing, observations = _check_objects(origin, names, checked)
    unverified = _dated_signatures(observations, previous, observed_at)
    carried = unverified + ((database_signature,) if database_signature is not None else ())
    settled = _settled_signature(unverified, observed_at)
    if settled is not None:
        return Arrival(
            checkpoint_id=name,
            state="invalid",
            detail=(
                f"object {settled.object_hash} arrived whole with the wrong digest"
            ),
            missing_objects=missing,
            unverified=carried,
            observed_at=observed_at,
        )
    if missing or unverified:
        return Arrival(
            checkpoint_id=name,
            state="arriving",
            detail=_arriving_detail(missing, unverified),
            missing_objects=missing,
            unverified=carried,
            observed_at=observed_at,
            database_modified=modified,
        )
    return Arrival(
        checkpoint_id=name,
        state="complete",
        observed_at=observed_at,
        database_modified=modified,
    )


def _read_database(
    origin: OriginStore,
    name: str,
    manifest: Manifest,
    previous: Arrival | None,
    observed_at: str,
    source: tuple,
    refuse_unreadable: bool,
) -> Arrival | tuple[tuple[str, ...], ObjectSignature | None]:
    """Read the checkpoint's database into a scratch copy, check it and convert
    it, and answer the file objects it names with, where it did not hash to
    `database.hash`, its dated signature; or the checkpoint's `Arrival` where
    the database decides it.

    A database shorter than `database.size` is not read while its signature is
    unsettled; one that reads whole and hashes wrong is tracked by its signature
    as an object is, and read for its well-formedness once that settles. What
    was observed of it is kept at its file's key (`OriginStore.
    note_database_observation`): the window is dated from the earliest
    observation of that key, in a previous pass, in memory or in the record.
    A database that settled and read well-formed is answered from the
    observation while its key holds.

    A local failure — a scratch directory or a copy that cannot be made,
    written or opened, or SQLite failing on the copy for a reason of the
    machine's — answers the checkpoint `arriving` with the reason, and nothing
    is noted of it (sharing.md § Arrival states).
    """
    record = manifest.database
    missing = Arrival(
        checkpoint_id=name,
        state="arriving",
        detail="the database is not yet available",
        missing_objects=(record.hash,),
        observed_at=observed_at,
    )
    try:
        path = origin.database_path(name)
        stat = os.stat(path)
        key = origin_module.file_key(stat, path)
    except OSError as exc:
        if refuse_unreadable and not isinstance(exc, (FileNotFoundError, NotADirectoryError)):
            raise origin_module.unreadable_file(path, exc) from exc
        return missing
    if not S_ISREG(stat.st_mode):
        return missing
    signature = ObjectSignature(
        object_hash=record.hash, size=stat.st_size, mtime_ns=stat.st_mtime_ns
    )
    observation = origin.database_observation(name, key)
    if observation is not None and observation.objects is not None:
        # Settled, well-formed under another hash, at this key: read once.
        return observation.objects, replace(signature, first_seen_at=observation.first_seen_at)
    # An Arrival alone carries only size/mtime, not the database's full file
    # identity. A different handle may receive a previous pass from before a
    # same-size/mtime rewrite. Only this handle's matching source observation
    # or the persisted strong-key record can continue that database's window.
    database_previous = (
        previous
        if origin.arrival_source(name) == source
        else None
    )
    (dated,) = _dated_signatures((signature,), database_previous, observed_at)
    if observation is not None and observation.first_seen_at < dated.first_seen_at:
        dated = replace(dated, first_seen_at=observation.first_seen_at)
    settled = _settled_signature((dated,), observed_at) is not None

    def observed(objects: tuple[str, ...] | None = None) -> None:
        seen = DatabaseObservation(dated.first_seen_at, objects)
        if seen != observation:
            origin.note_database_observation(name, key, seen)

    if stat.st_size < record.size and not settled:
        observed()
        return _database_moving(name, dated, observed_at)
    scratch: Path | None = None
    try:
        with database.local_work(origin.scratch_root() or Path(tempfile.gettempdir())):
            scratch = _scratch_directory(origin)
            copy = scratch / "database.db"
            read = origin.copy_database(name, record, copy, remembered=True)
            if read.key != key:
                return missing
            if not read.verified and not settled:
                observed()
                return _database_moving(name, dated, observed_at)
            if not read.read:
                # Settled at a key read wrong before: read once more, for its form.
                read = origin.copy_database(name, record, copy, remembered=False)
                if read.key != key:
                    return missing
            checked = _checked(origin, name, record, copy, read, observed_at)
            if isinstance(checked, Arrival):
                return checked
            names, modified = checked
            if not modified:
                return names, None
            observed(names)
            return names, dated
    except OriginFileUnreadableError:
        if refuse_unreadable:
            raise
        return missing
    except NotFoundError:
        return missing
    except database.LocalFailureError as exc:
        return _local_arrival(name, record, previous, observed_at, exc)
    finally:
        if scratch is not None:
            shutil.rmtree(scratch, ignore_errors=True)


def _local_arrival(
    name: str,
    record: CheckpointDatabase,
    previous: Arrival | None,
    observed_at: str,
    failure: database.LocalFailureError,
) -> Arrival:
    """A checkpoint whose read failed for a reason of this machine's: still
    arriving, its detail the failure's text, which gives the reason and the
    directory the scratch copies are made in, and marked `local_failure`.

    Of ``previous`` it carries the file objects' signatures as they are, so no
    object's window starts again for it; the database's own is left out, its
    window kept by its file's own source (`_read_database`).
    """
    carried = tuple(
        signature
        for signature in (previous.unverified if previous is not None else ())
        if signature.object_hash != record.hash
    )
    return Arrival(
        checkpoint_id=name,
        state="arriving",
        # The detail of a checkpoint whose read failed locally.
        detail=f"the checkpoint could not be read on this machine: {failure}",
        unverified=carried,
        observed_at=observed_at,
        local_failure=True,
    )


def _checked(
    origin: OriginStore,
    name: str,
    record: CheckpointDatabase,
    copy: Path,
    read: DatabaseRead,
    observed_at: str,
) -> Arrival | tuple[tuple[str, ...], bool]:
    """Steps 2 and 3 of reading a checkpoint over the scratch copy, then its
    file and member rows and its record directories' roots
    (`database.needed_objects`), then, its connection closed, what a checkpoint
    leaves empty (`database.not_left_empty`): the objects it names and whether
    it hashed wrong, or `invalid` where it is not well-formed, where a row or a
    root breaks its rule, or where it holds what a checkpoint leaves empty. A
    row naming a family or an anchor kind this build does not know raises
    `CheckpointUnsupportedError` before what stays empty is read. The objects a
    verified database names are remembered under its file's signature, and
    persisted where the handle keeps a record; an `invalid` or `unsupported`
    database, by its file's key. A local failure of SQLite's is raised as it
    comes: the readers' as `LocalFailureError`, and that of its own connection
    as SQLite's error, which the block it runs in (`database.local_work`)
    raises as `LocalFailureError`. Nothing is remembered of it."""
    modified = not read.verified
    fault = read.fault
    if fault is None:
        fault = database.not_well_formed(copy, record.schema_version)
    if fault is None:
        fault = database.not_converted(copy)
    if fault is None:
        try:
            conn = sqlite3.connect(f"{copy.resolve().as_uri()}?mode=ro", uri=True)
        except sqlite3.Error as exc:
            if database.local_failure(exc):
                raise
            fault = f"the database cannot be read: {exc}"
        else:
            try:
                names = database.needed_objects(conn)
            except CheckpointInvalidError as exc:
                fault = str(exc)
            except CheckpointUnsupportedError as exc:
                origin.note_database_fault(name, read.key, "unsupported", str(exc))
                raise
            finally:
                conn.close()
    if fault is None:
        fault = database.not_left_empty(copy)
    if fault is not None:
        detail = f"the checkpoint's database is not well-formed: {fault}"
        origin.note_database_fault(name, read.key, "invalid", detail)
        return Arrival(checkpoint_id=name, state="invalid", detail=detail, observed_at=observed_at)
    if not modified:
        origin.note_database_objects(name, read, names)
    return names, modified


def _database_moving(name: str, dated: ObjectSignature, observed_at: str) -> Arrival:
    """A database still moving: shorter than its size, or read and hashed wrong
    while its signature is unsettled."""
    return Arrival(
        checkpoint_id=name,
        state="arriving",
        detail="the database is still changing",
        unverified=(dated,),
        observed_at=observed_at,
    )


def _scratch_directory(origin: OriginStore) -> Path:
    """A classification's own scratch directory: in the handle's cache for the
    origin where it keeps one, the system's temporary directory otherwise."""
    root = origin.scratch_root()
    if root is None:
        return Path(tempfile.mkdtemp(prefix=_SCRATCH_PREFIX))
    root.mkdir(parents=True, exist_ok=True)
    directory = root / f"{_SCRATCH_PREFIX}{uuid.uuid4().hex[:16]}"
    directory.mkdir()
    return directory


def scan_origin(
    origin: OriginStore, *, previous: Mapping[str, Arrival] | None = None
) -> dict[str, Arrival]:
    """Classify every checkpoint the origin holds.

    Each file object is checked once in the pass, and every checkpoint naming
    it reads that answer; nothing of it outlives the pass. A checkpoint whose
    file is gone by the time the pass reaches it is left out: the listing and
    the reads are separate steps, and a transport writing into the folder is
    what sits between them.
    """
    prior = previous or {}
    arrivals: dict[str, Arrival] = {}
    checked: _Checked = {}
    identity = origin.identity()
    for checkpoint_id in origin.list_checkpoint_ids():
        try:
            arrivals[checkpoint_id] = _classify_checkpoint(
                origin, checkpoint_id, prior.get(checkpoint_id), checked,
                identity=identity,
            )
        except NotFoundError:
            continue
    if origin.identity() != identity:
        raise origin_module.OriginUnavailableError(
            f"The origin at {origin.root} changed while its checkpoints were being read."
        )
    return arrivals


def note_signatures(origin: OriginStore) -> dict[str, tuple[int, int]] | None:
    """Each note file's ``(size, mtime_ns)``, by the checkpoint id it names.

    A listing of `notes/` and a stat per file, which is what the watcher
    compares between passes to see a note written, rewritten or removed; no
    note is read. Only ``<checkpoint-id>.json`` counts, so a transport's
    conflict copy is ignored, as it is among the checkpoints, and so is a
    writer's temporary sibling. Empty where `notes/` is absent; ``None`` where
    it cannot be read — not a directory, not listable, or an entry that cannot
    be stat'ed for any reason but its having gone since the listing — which
    says nothing about the notes, so the watcher keeps what it last recorded.
    """
    directory = origin.root / NOTES_DIRNAME
    signatures: dict[str, tuple[int, int]] = {}
    try:
        with os.scandir(directory) as entries:
            for entry in entries:
                name = entry.name.removesuffix(".json")
                if name == entry.name or not is_object_hash(name):
                    continue
                try:
                    stat = entry.stat()
                except FileNotFoundError:
                    # Replaced or removed between the listing and the stat.
                    continue
                signatures[name] = (stat.st_size, stat.st_mtime_ns)
    except FileNotFoundError:
        return {}
    except OSError:
        return None
    return signatures


def _check_objects(
    origin: OriginStore, names: tuple[str, ...], checked: _Checked
) -> tuple[tuple[str, ...], tuple[ObjectSignature, ...]]:
    """Verify every file object the database names, once in the pass:
    an object ``checked`` holds is answered from it.

    Returns the hashes that could not be read, and a signature per object that
    read whole and hashed wrong.
    """
    missing: list[str] = []
    unverified: list[ObjectSignature] = []
    for name in names:
        answer = checked.get(name)
        if answer is None:
            answer = checked[name] = origin.check_object(name)
        verified, wrong = answer
        if verified:
            continue
        if wrong is None:
            missing.append(name)
        else:
            unverified.append(wrong)
    return tuple(missing), tuple(unverified)


def _dated_signatures(
    observations: tuple[ObjectSignature, ...],
    previous: Arrival | None,
    observed_at: str,
) -> tuple[ObjectSignature, ...]:
    """Carry each unchanged signature's first observation forward.

    A signature the previous pass saw unchanged keeps the moment it was first
    seen; one that has moved, or that no previous pass recorded, starts its
    window at this pass.
    """
    earlier = {
        signature.identity: signature
        for signature in (previous.unverified if previous is not None else ())
    }
    dated = []
    for signature in observations:
        before = earlier.get(signature.identity)
        first_seen_at = (
            before.first_seen_at
            if before is not None and before.first_seen_at
            else observed_at
        )
        dated.append(
            ObjectSignature(
                object_hash=signature.object_hash,
                size=signature.size,
                mtime_ns=signature.mtime_ns,
                first_seen_at=first_seen_at,
            )
        )
    return tuple(dated)


def _settled_signature(
    unverified: tuple[ObjectSignature, ...], observed_at: str
) -> ObjectSignature | None:
    """The first object whose wrong digest has held still long enough to count."""
    now = _moment(observed_at)
    if now is None:
        return None
    for signature in unverified:
        first_seen = _moment(signature.first_seen_at)
        if first_seen is None:
            continue
        if (now - first_seen).total_seconds() >= _ARRIVAL_SETTLE_SECONDS:
            return signature
    return None


def _moment(value: str) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def _arriving_detail(
    missing: tuple[str, ...], unverified: tuple[ObjectSignature, ...]
) -> str:
    parts = []
    if missing:
        parts.append(f"{_plural(len(missing), 'object')} not yet available")
    if unverified:
        parts.append(f"{_plural(len(unverified), 'object')} still changing")
    return "; ".join(parts)


def _plural(count: int, noun: str) -> str:
    return f"{count} {noun}" if count == 1 else f"{count} {noun}s"


__all__ = [
    "classify_checkpoint",
    "note_signatures",
    "scan_origin",
]
