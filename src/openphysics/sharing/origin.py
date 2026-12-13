"""An origin folder: its identity, its objects, and its checkpoints.

An origin is a user-selected folder holding an append-only history. Nothing in it
is edited or removed: an object is one file's bytes, named by their SHA-256, and a
checkpoint is a directory named by the SHA-256 of its manifest, holding that
manifest and the compressed database the manifest names by hash, so identical
bytes are one file and a republished checkpoint is the same directory.
Folder-sharing software is the transport, which means every write here has to
survive being observed halfway through by another machine: each one goes to a
temporary sibling, is made durable, is moved into place with :func:`os.replace`,
and its directory is made durable too, and the manifest is written only once
every object and the database it names are durably in place. A Push writing many
objects makes their copies durable together and each directory once
(:meth:`OriginStore.write_objects`).

A database is never opened where it lies here: :meth:`OriginStore.copy_database`
reads it, hashing every byte, into a local file a caller then opens.

:func:`manifest_to_json` and :func:`manifest_from_json` are the one codec between
the dataclasses and the on-disk shape. Decoding separates two refusals, because
the arrival states turn on the difference: a structural fault is a
``ValidationError`` and so an `invalid` checkpoint, while a family, scope key or
disposition value this build does not know, or a database schema version above
this build's, is a ``CheckpointUnsupportedError`` and so an `unsupported` one.

Beside each checkpoint the folder may hold its note, `notes/<checkpoint-id>.json`:
a label and a message set at or after the Push. It is the one kind of file here
that is rewritten, whole, through the same temporary sibling, and nothing
depends on it: a note that is missing or does not decode reads as the empty
note, and no classification, hash or plan reads it.

A file in the folder is read only where it is a regular file
(:func:`open_regular`): a pipe or a device under a checkpoint's, an object's or
a note's name is never read or waited on, and no file is read past the size its
descriptor reports. A read that fails for another reason than the file's
absence is an unavailable origin (``OriginFileUnreadableError``).

The sharing contract's Checkpoints, Objects and integrity, Origin folder
layout, Arrival states and Checkpoint notes sections own these rules.
"""

from __future__ import annotations

import contextlib
import ctypes
import errno
import hashlib
import io
import json
import os
import re
import sys
import threading
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from stat import S_ISREG
from typing import Any, BinaryIO, NamedTuple, get_args
from uuid import uuid4

from ..common import utc_now
from ..oscompat.file_versions import file_change_token
from ..oscompat.regular_files import open_regular_file
from ..errors import (
    CheckpointInvalidError,
    CheckpointUnsupportedError,
    ConflictError,
    NotFoundError,
    OriginUnavailableError,
    ValidationError,
)
from ..store._internal import new_uid
from ..store.migration import SCHEMA_VERSION
from . import SHARING_FORMAT_VERSION
from .canonical import (
    canonical_json,
    is_contained_path,
    is_object_hash,
    is_text,
    object_hash,
    require_object_hash,
)
from .database import Decompression, local_work
from .types import (
    OBJECTS_PER_REPORT,
    Arrival,
    Audience,
    Checkpoint,
    CheckpointDatabase,
    CheckpointNote,
    CreatedWith,
    Disposition,
    IdentityEvent,
    Manifest,
    ObjectSignature,
    OriginIdentity,
    ProvenanceEntry,
    ProvenanceKind,
    RemovalDecision,
    ScopeKey,
    UnitDisposition,
    UnitRef,
)


#: The origin's identity file, written once when the origin is created.
ORIGIN_FILE_NAME = "openphysics-origin.json"

#: The checkpoint directory and the object directory inside an origin folder.
CHECKPOINTS_DIRNAME = "checkpoints"
OBJECTS_DIRNAME = "objects"

#: What one checkpoint's directory, `checkpoints/<checkpoint-id>/`, holds: its
#: manifest, whose bytes hash to the directory's name, and its database,
#: compressed, whose hash the manifest names.
CHECKPOINT_FILE_NAME = "checkpoint.json"
DATABASE_FILE_NAME = "database.db.xz"

#: The suffix of the file, beside a handle's verified-object record, that holds
#: the file objects one checkpoint's verified database names:
#: `<checkpoint-id>.objects` (sharing.md § Materialization cache and staging).
DATABASE_OBJECTS_SUFFIX = ".objects"

#: The suffix of the file per checkpoint, beside the verified-object record, that
#: keeps what classification observed of its database while it did not verify.
DATABASE_OBSERVATION_SUFFIX = ".unverified"

#: How much of a file one read takes, and how much one decompression step gives
#: back, while a database is copied.
_COPY_CHUNK = 1024 * 1024

#: The directory of the checkpoints' notes, one `<checkpoint-id>.json` each.
NOTES_DIRNAME = "notes"

#: The note file's own format version.
NOTE_FORMAT_VERSION = 1

#: A note's two fields; each carries `<field>_changed_at` and `<field>_changed_by`.
_NOTE_FIELDS = ("label", "message")

#: A note time's form, the manifest's `created_at`'s: zero-padded, so two times
#: compare as strings.
_NOTE_TIME = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z")

_AUDIENCES: tuple[str, ...] = get_args(Audience)
_SCOPE_KEYS: frozenset[str] = frozenset(get_args(ScopeKey))
_PROVENANCE_KINDS: frozenset[str] = frozenset(get_args(ProvenanceKind))
_DISPOSITIONS: frozenset[str] = frozenset(get_args(Disposition))
_REMOVAL_DECISIONS: frozenset[str] = frozenset(get_args(RemovalDecision))

#: An origin id is minted by ``store/_internal.py new_uid``, and it names a
#: directory in the materialization cache, so its shape is checked where it is
#: read: an origin folder is written by other people's builds.
_ORIGIN_ID = re.compile(r"^origin-[0-9a-f]{16}$")

_MANIFEST_KEYS: tuple[str, ...] = (
    "format_version",
    "origin",
    "collaborator_name",
    "created_at",
    "scope",
    "created_with",
    "database",
    "settings",
    "provenance",
)


def is_origin_id(value: object) -> bool:
    """Whether ``value`` has the shape ``new_uid`` mints an origin id in."""
    return isinstance(value, str) and _ORIGIN_ID.match(value) is not None


class OriginStore:
    """A handle on one origin folder.

    Construction is free and binds no filesystem: an attached origin whose folder
    has gone away still has a handle, and the operation that needs the folder is
    the one that reports it unavailable.
    """

    def __init__(self, root: Path, *, verified: Path | None = None) -> None:
        self.root = Path(root)
        self._resolved_root: str | None = None
        self._identity: tuple[tuple[Any, ...], OriginIdentity] | None = None
        # The objects this handle has verified, keyed (hash, size, mtime_ns). An
        # object whose signature is unchanged is not rehashed, which together
        # with discovery's sticky `complete` is what bounds verification cost
        # over an origin that only ever grows.
        self._verified: set[tuple[str, int, int]] = set()
        # The file objects each verified database names, persisted one file per
        # checkpoint beside that record, so a new process's first
        # classification of a checkpoint reads its file and stats the objects
        # rather than copying its database.
        self._objects_record = (
            None if verified is None else _DatabaseObjectsFiles(Path(verified).parent, self.root)
        )
        # What classification observed of each database that does not verify,
        # persisted one file per checkpoint beside that record, so a handle
        # opened later continues a database's settle window rather than starting
        # it again, and reads a settled one once at its file's key.
        self._observations_record = (
            None
            if verified is None
            else _DatabaseObservationFiles(Path(verified).parent, self.root)
        )
        # Where a workspace persists them, so a new process starts from what an
        # earlier one verified (sharing.md § Materialization cache and staging).
        self._record = (
            None
            if verified is None
            else _VerifiedRecord(
                Path(verified), self.root, self._objects_record, self._observations_record
            )
        )
        # The last classification this handle produced per checkpoint. A
        # classification with no `previous` of its own reads it, so an operation
        # inherits what the watcher's passes through this handle established —
        # the settle window above all, which one pass cannot decide alone.
        self._arrivals: dict[str, Arrival] = {}
        self._arrival_sources: dict[str, tuple[Any, ...]] = {}
        # What classification found wrong, by the file's key (`file_key`): a
        # manifest whose own bytes decided an `invalid` or `unsupported` state,
        # and an object that read whole with the wrong digest. A file whose key
        # holds is not read again for classification; one whose key moves is
        # (sharing.md § discovery.py).
        self._manifest_faults: dict[str, tuple[str, _FileKey, tuple[str, str]]] = {}
        self._wrong_digests: dict[str, _FileKey] = {}
        # A database that settled not well-formed, or whose rows name what this
        # build does not know, by checkpoint id, at its file's key, with the
        # state it settled into and the classification's detail.
        self._database_faults: dict[str, tuple[_FileKey, tuple[str, str]]] = {}
        # The file objects each database this handle read names, by checkpoint
        # id, with the signature the database was verified at, where the handle
        # keeps no record to hold them.
        self._database_objects: dict[str, tuple[_DatabaseSignature, tuple[str, ...]]] = {}
        # What classification observed of each database that does not verify,
        # by checkpoint id, at the database file's key.
        self._database_observations: dict[str, tuple[_FileKey, DatabaseObservation]] = {}
        self._database_observations_lock = threading.Lock()
        # Each note this handle decoded, by its file's key.
        self._notes: dict[str, tuple[_FileKey, CheckpointNote]] = {}

    # --- identity ---------------------------------------------------------

    @classmethod
    def create(
        cls,
        root: Path,
        *,
        label: str,
        audience: Audience,
    ) -> OriginStore:
        """Create an origin in ``root`` and return a handle on it.

        Input validation comes before the folder is touched, and the origin
        file's bytes are built before its directories are made. Exclusive
        publication refuses a concurrent winner without replacing its identity.
        Each directory made, the folder and its missing parents among them, is
        made durable in the directory holding it.
        """
        root = Path(root)
        if not is_text(label):
            raise ValidationError("An origin's label must be text that encodes as UTF-8.")
        cleaned_label = label.strip()
        if not cleaned_label:
            raise ValidationError("An origin needs a label.")
        if audience not in _AUDIENCES:
            raise ValidationError(
                f"an origin's audience is one of {', '.join(_AUDIENCES)}: "
                f"{audience!r}"
            )
        origin_file = root / ORIGIN_FILE_NAME
        if origin_file.exists():
            raise ConflictError(f"{root} already holds an origin")
        payload = canonical_json(
            {
                "format_version": SHARING_FORMAT_VERSION,
                "origin_id": new_uid("origin"),
                "label": cleaned_label,
                "audience": audience,
                "created_at": utc_now(),
            }
        )
        gained = dict.fromkeys(
            (
                *make_directories(root / CHECKPOINTS_DIRNAME),
                *make_directories(root / OBJECTS_DIRNAME),
            )
        )
        try:
            _create_durably(origin_file, payload)
        except FileExistsError as exc:
            raise ConflictError(f"{root} already holds an origin") from exc
        fsync_directories(directory for directory in gained if directory != root)
        return cls(root)

    def identity(self) -> OriginIdentity:
        """The origin's record, reused while its strong file version holds."""
        origin_file = self.root / ORIGIN_FILE_NAME
        try:
            read = os.stat(origin_file)
            key = (read.st_dev, *file_key(read, origin_file))
            if self._identity is not None and self._identity[0] == key:
                return self._identity[1]
            with open_regular(origin_file) as handle:
                opened = os.fstat(handle.fileno())
                key = (opened.st_dev, *file_key(opened, handle.fileno()))
                raw = handle.read()
                if (opened.st_dev, *file_key(os.fstat(handle.fileno()), handle.fileno())) != key:
                    raise _changing(os.fspath(origin_file))
        except OSError as exc:
            raise OriginUnavailableError(
                f"no origin folder at {self.root}: {exc}"
            ) from exc
        try:
            payload = json.loads(raw)
        except (ValueError, RecursionError) as exc:
            # Nesting too deep for the decoder is an origin file that does not
            # parse: malformed, so the folder does not hold a usable origin.
            raise ValidationError(f"malformed origin file at {origin_file}") from exc
        if not isinstance(payload, Mapping):
            raise ValidationError(f"malformed origin file at {origin_file}")
        origin_id = payload.get("origin_id")
        label = payload.get("label")
        audience = payload.get("audience")
        format_version = payload.get("format_version")
        if not isinstance(origin_id, str) or not _ORIGIN_ID.match(origin_id):
            raise ValidationError(
                f"origin file has no origin-<uuid4 hex:16> origin_id: {origin_file}"
            )
        if not is_text(label) or not label:
            raise ValidationError(f"origin file has no label: {origin_file}")
        if audience not in _AUDIENCES:
            raise ValidationError(
                f"origin file audience is one of {', '.join(_AUDIENCES)}: "
                f"{audience!r}"
            )
        if not isinstance(format_version, int) or isinstance(format_version, bool):
            raise ValidationError(
                f"origin file has no integer format_version: {origin_file}"
            )
        created_at = payload.get("created_at")
        identity = OriginIdentity(
            origin_id=origin_id,
            label=label,
            audience=audience,
            format_version=format_version,
            created_at=created_at if isinstance(created_at, str) else "",
        )
        self._identity = (key, identity)
        return identity

    # --- objects ----------------------------------------------------------

    def object_path(self, object_hash: str) -> Path:
        """Where the object named ``object_hash`` lives: ``objects/<aa>/<hash>``."""
        name = require_object_hash(object_hash)
        return self.root / OBJECTS_DIRNAME / name[:2] / name

    def has_object(self, object_hash: str) -> bool:
        """Whether the object's file is present, without reading its bytes. An
        entry at its name that cannot be stat'ed, or is not a regular file, is a
        file that cannot be read (sharing.md § origin.py)."""
        path = self.object_path(object_hash)
        try:
            stat = os.stat(path)
        except (FileNotFoundError, NotADirectoryError):
            return False
        except OSError as exc:
            raise unreadable_file(path, exc) from exc
        if not S_ISREG(stat.st_mode):
            raise unreadable_file(path, OSError(errno.EINVAL, "not a regular file"))
        return True

    def read_object(self, object_hash: str) -> bytes:
        """Read an object's bytes, verifying that they hash to its name."""
        name = require_object_hash(object_hash)
        path = self.object_path(name)
        try:
            with open_regular(path) as handle:
                # The signature of the file whose bytes are hashed, taken before
                # they are read: a rewrite during or after the read moves it.
                read = os.fstat(handle.fileno())
                payload = handle.read()
        except (FileNotFoundError, NotADirectoryError) as exc:
            raise NotFoundError(
                f"object {name} is not in the origin at {self.root}"
            ) from exc
        except OSError as exc:
            raise unreadable_file(path, exc) from exc
        if _object_hash(payload) != name:
            raise ValidationError(f"object {name} does not hash to its name")
        self._remember((name, read.st_size, read.st_mtime_ns))
        return payload

    def write_object(self, payload: bytes) -> str:
        """Store ``payload`` under its own hash and return it.

        Idempotent: the origin is append-only and identical bytes are one object,
        so an object already present — a file that verifies under the hash — is
        left exactly as it is. A file under the hash that does not verify is not
        that object, and the object is written over it the way every object is
        written.
        """
        self._require_available()
        name = _object_hash(payload)
        path = self.object_path(name)
        if self.verify_object_bytes(name):
            return name
        written = write_durably(path, payload)
        self._remember((name, written.st_size, written.st_mtime_ns))
        return name

    def write_objects(
        self, payloads: Iterable[bytes], *, owner: str | None = None
    ) -> tuple[str, ...]:
        """Store several objects, each under its own hash, and return the hashes.

        As :meth:`write_object` stores one, with the durability batched
        (sharing.md § Write order). The payloads are taken as they come, each
        written to its temporary copy and let go; the copies are made durable
        together and moved into place in batches of at most `OBJECTS_PER_REPORT`, and each
        directory whose entries changed, the one holding each directory it made
        among them, is fsynced once after the last. An object already present
        whole is left as it is.

        Given an ``owner`` — a Push gives its attempt id — each temporary copy
        is ``.<hash>.<owner>.tmp``, which :meth:`remove_temporaries` finds again
        after a stopped process left it. A write that fails removes the copies
        it made.
        """
        self._require_available()
        names: list[str] = []
        seen: set[str] = set()
        pending: list[tuple[str, Path, Path]] = []
        changed: dict[Path, None] = {}
        gained: dict[Path, None] = {}

        def place() -> None:
            make_durable(temporary for _, temporary, _ in pending)
            for name, temporary, path in pending:
                # The copy's own signature, taken before it is placed: a rename
                # keeps it, and a change after the placing moves it.
                written = temporary.stat()
                self._place(temporary, path)
                self._remember((name, written.st_size, written.st_mtime_ns))
                changed[path.parent] = None
            pending.clear()

        try:
            for payload in payloads:
                name = _object_hash(payload)
                names.append(name)
                if name not in seen and not self.verify_object_bytes(name):
                    path = self.object_path(name)
                    gained.update(dict.fromkeys(make_directories(path.parent)))
                    temporary = _temporary_copy(path, owner)
                    # Tracked before it exists, so a write that fails part-way
                    # is removed with the rest.
                    pending.append((name, temporary, path))
                    with open(temporary, "wb") as handle:
                        handle.write(payload)
                seen.add(name)
                # The bytes go before the next payload is read.
                del payload
                if len(pending) >= _WRITE_BATCH:
                    place()
            place()
        except BaseException:
            for _, temporary, _ in pending:
                temporary.unlink(missing_ok=True)
            raise
        fsync_directories([*changed, *gained])
        self.flush_verified()
        return tuple(names)

    def _place(self, temporary: Path, path: Path) -> None:
        """Move one durable temporary copy into its place: an object's, or a
        checkpoint's database's."""
        os.replace(temporary, path)

    def remove_temporaries(
        self,
        object_hashes: Iterable[str],
        *,
        owner: str,
        checkpoint_id: str | None = None,
    ) -> None:
        """Remove ``owner``'s temporary copies of the objects named, and, where
        ``checkpoint_id`` is given, of that checkpoint's database, manifest and
        note: those a process stopped inside :meth:`write_objects`,
        :meth:`write_database`, :meth:`write_checkpoint` or :meth:`set_note`
        left in the origin. A checkpoint's directory that is no directory, and a
        `notes/` that is no directory or cannot be opened, are passed over."""
        for name in dict.fromkeys(object_hashes):
            _temporary_copy(self.object_path(name), owner).unlink(missing_ok=True)
        if checkpoint_id is not None:
            for path in (self.database_path(checkpoint_id), self.checkpoint_path(checkpoint_id)):
                try:
                    _temporary_copy(path, owner).unlink(missing_ok=True)
                except NotADirectoryError:
                    pass
            try:
                _temporary_copy(self.note_path(checkpoint_id), owner).unlink(
                    missing_ok=True
                )
            except OSError:
                pass

    def verify_object(self, object_hash: str) -> bool:
        """Whether the object resolves and its bytes hash to its name.

        ``False`` covers both an object that cannot be read — absent, an
        online-only placeholder, a permission or I/O error — and one that reads
        whole and hashes wrong; :meth:`check_object` tells them apart.
        """
        return self.check_object(object_hash)[0]

    def check_object(self, object_hash: str) -> tuple[bool, ObjectSignature | None]:
        """What classification asks of an object: whether it verifies, and where
        it does not, the signature at which it read whole with the wrong digest,
        or ``None`` where it could not be read.

        The object is read at most once, hashed as it streams, and not at all
        where its signature is one the verified-object cache holds or its
        file's key one at which it read wrong before; those answer
        classification alone (sharing.md § discovery.py, ruling R40).
        """
        name = require_object_hash(object_hash)
        # A plain string path: a classification stats every object a checkpoint
        # names, and building a `Path` for each costs as much as the stat.
        path = os.path.join(self.root, OBJECTS_DIRNAME, name[:2], name)
        try:
            stat = os.stat(path)
        except OSError:
            return False, None
        if S_ISREG(stat.st_mode) and self._known((name, stat.st_size, stat.st_mtime_ns)):
            return True, None
        try:
            with open_regular(path) as handle:
                # The key is the open file's, as the memo records it: a path's
                # stat and a descriptor's differ in the times some platforms
                # report.
                read = os.fstat(handle.fileno())
                key = file_key(read, handle.fileno())
                if self._wrong_digests.get(name) == key:
                    return False, _signature(name, read)
                digest = hashlib.file_digest(handle, "sha256").hexdigest()
                if file_key(os.fstat(handle.fileno()), handle.fileno()) != key:
                    raise _changing(path)
        except OSError:
            return False, None
        return self._verified_as(name, digest, read, key)

    def _verified_as(
        self, name: str, digest: str, read: os.stat_result, key: _FileKey
    ) -> tuple[bool, ObjectSignature | None]:
        """Record what one read of an object found: verified at its signature,
        or wrong at its file's key."""
        if digest == name:
            self._wrong_digests.pop(name, None)
            self._remember((name, read.st_size, read.st_mtime_ns))
            return True, None
        self._wrong_digests[name] = key
        return False, _signature(name, read)

    def verify_object_bytes(self, object_hash: str) -> bool:
        """Whether the object resolves and its bytes, read now, hash to its name.

        Nothing remembered is asked (ruling R40): a rewrite that kept the
        object's size and modification time is caught here. It is how the
        writers and a Push decide that the origin already holds an object whole.
        """
        name = require_object_hash(object_hash)
        read = _hash_file(os.path.join(self.root, OBJECTS_DIRNAME, name[:2], name))
        if read is None or read[0] != name:
            return False
        self._wrong_digests.pop(name, None)
        self._remember((name, read[1], read[2]))
        return True

    def flush_verified(self) -> None:
        """Persist the objects verified since the record was last written."""
        if self._record is not None:
            self._record.flush()

    def _known(self, signature: tuple[str, int, int]) -> bool:
        if self._record is not None and not self._record.loaded:
            self._verified.update(self._record.load())
        return signature in self._verified

    def _remember(self, signature: tuple[str, int, int]) -> None:
        if signature in self._verified:
            return
        self._verified.add(signature)
        if self._record is not None:
            self._record.add(signature)

    # --- checkpoints ------------------------------------------------------

    def checkpoint_path(self, checkpoint_id: str) -> Path:
        """Where the manifest of ``checkpoint_id`` lives:
        `checkpoints/<checkpoint-id>/checkpoint.json`."""
        name = require_object_hash(checkpoint_id, what="checkpoint id")
        return self.root / CHECKPOINTS_DIRNAME / name / CHECKPOINT_FILE_NAME

    def database_path(self, checkpoint_id: str) -> Path:
        """Where the database of ``checkpoint_id`` lives:
        `checkpoints/<checkpoint-id>/database.db.xz`."""
        name = require_object_hash(checkpoint_id, what="checkpoint id")
        return self.root / CHECKPOINTS_DIRNAME / name / DATABASE_FILE_NAME

    def list_checkpoint_ids(self) -> tuple[str, ...]:
        """Every checkpoint id the folder holds, sorted.

        A checkpoint is a hash-named directory under `checkpoints/` holding an
        entry named `checkpoint.json`: a directory without one is a Push that
        has not reached its last step, and is passed by, and a transport's
        conflict copy, which carries the sync service's own suffix, is not a
        hash-named directory.
        """
        self._require_available()
        directory = self.root / CHECKPOINTS_DIRNAME
        try:
            entries = [entry.name for entry in os.scandir(directory)]
        except FileNotFoundError:
            return ()
        except OSError as exc:
            raise OriginUnavailableError(
                f"cannot read the checkpoints of the origin at {self.root}: {exc}"
            ) from exc
        held: list[str] = []
        for name in entries:
            if not is_object_hash(name):
                continue
            try:
                os.lstat(os.path.join(directory, name, CHECKPOINT_FILE_NAME))
            except (FileNotFoundError, NotADirectoryError):
                continue
            except OSError:
                # An entry that cannot be told is listed: classification
                # answers it as a manifest that cannot be read yet.
                pass
            held.append(name)
        return tuple(sorted(held))

    def read_checkpoint(self, checkpoint_id: str) -> Checkpoint:
        """Read one checkpoint, verified against its name and at the format
        version this build writes; any other version is unsupported."""
        self._require_available()
        name = require_object_hash(checkpoint_id, what="checkpoint id")
        path = self.checkpoint_path(name)
        try:
            with open_regular(path) as handle:
                raw = handle.read()
        except (FileNotFoundError, NotADirectoryError) as exc:
            raise NotFoundError(
                f"checkpoint {name} is not in the origin at {self.root}"
            ) from exc
        except OSError as exc:
            raise unreadable_file(path, exc) from exc
        manifest = parse_checkpoint(name, raw)
        self.require_checkpoint_origin(manifest)
        return Checkpoint(checkpoint_id=name, manifest=manifest)

    def require_checkpoint_origin(self, manifest: Manifest) -> None:
        """Refuse history belonging to a different containing origin."""
        origin_id = self.identity().origin_id
        if manifest.origin != origin_id:
            raise CheckpointInvalidError(
                f"the manifest names origin {manifest.origin}, "
                f"not its containing origin {origin_id}"
            )

    def checkpoint_source_key(
        self, checkpoint_id: str, *, identity: OriginIdentity | None = None
    ) -> tuple[Any, ...]:
        """The containing origin and current manifest/database file versions.

        File identity and the change token catch replacements and in-place
        rewrites even when their size and modification time are restored.
        Missing or unreadable sources have no reusable version.
        """
        if self._resolved_root is None:
            self._resolved_root = str(self.root.resolve())
        identity = self.identity() if identity is None else identity
        keys: list[Any] = [
            self._resolved_root, identity.origin_id,
            (identity.format_version, identity.label, identity.audience, identity.created_at),
        ]
        for path in (self.checkpoint_path(checkpoint_id), self.database_path(checkpoint_id)):
            try:
                read = os.stat(path)
                key = (read.st_dev, *file_key(read, path)) if S_ISREG(read.st_mode) else None
            except OSError:
                key = None
            keys.append(key)
        return tuple(keys)

    def write_checkpoint(self, manifest: Manifest, *, owner: str | None = None) -> str:
        """Write ``manifest`` under the id its bytes hash to, and return that id.

        A file already at the path that holds exactly the manifest's bytes is
        the checkpoint, left as it is with its directory fsynced, so a resumed
        step 4 leaves it durable; any other file there is not the checkpoint,
        and the manifest is written over it (sharing.md § Write order), through
        a temporary copy named for ``owner`` where one is given, which
        :meth:`remove_temporaries` finds again after a stopped process left it.
        """
        self._require_available()
        self.require_checkpoint_origin(manifest)
        payload = manifest_bytes(manifest)
        name = _object_hash(payload)
        path = self.checkpoint_path(name)
        if _holds_exactly(path, payload):
            _fsync_directory(path.parent)
        else:
            write_durably(path, payload, owner=owner)
        return name

    def write_database(
        self,
        checkpoint_id: str,
        source: Path,
        database: CheckpointDatabase,
        *,
        owner: str | None = None,
    ) -> None:
        """Copy the staged compressed database at ``source`` into the checkpoint's
        directory, creating the directory (sharing.md § Write order).

        A file already there that hashes to ``database.hash`` is the database,
        left as it is with its directory fsynced; any other file there is not,
        and the database is written over it. The copy goes to a temporary
        sibling, named for ``owner`` where one is given, which is fsynced and
        moved into place; its directory is then fsynced, and the directory
        holding each directory the write made. A source whose bytes do not hash to
        ``database.hash`` is refused with `ValidationError` and nothing is
        placed.
        """
        self._require_available()
        name = require_object_hash(checkpoint_id, what="checkpoint id")
        path = self.database_path(name)
        directory = path.parent
        if self.verify_database_bytes(name, database):
            _fsync_directory(directory)
            return
        gained = make_directories(directory)
        temporary = _temporary_copy(path, owner)
        try:
            digest = hashlib.sha256()
            with open(source, "rb") as reader, open(temporary, "wb") as writer:
                while chunk := reader.read(_COPY_CHUNK):
                    digest.update(chunk)
                    writer.write(chunk)
                writer.flush()
                os.fsync(writer.fileno())
                written = os.fstat(writer.fileno())
            if digest.hexdigest() != database.hash:
                raise ValidationError(
                    f"The staged database of this Push is not the one its manifest "
                    f"records: {source} does not hash to {database.hash[:12]}. "
                    "Preview the Push again."
                )
            self._place(temporary, path)
        except BaseException:
            temporary.unlink(missing_ok=True)
            raise
        fsync_directories((directory, *gained))
        self._remember((database.hash, written.st_size, written.st_mtime_ns))
        self.flush_verified()

    def copy_database(
        self,
        checkpoint_id: str,
        database: CheckpointDatabase,
        destination: Path,
        *,
        remembered: bool = True,
    ) -> DatabaseRead:
        """Step 1 of reading a checkpoint (sharing.md § Reading a checkpoint).

        The compressed database is read through `open_regular`, no further than
        the size its descriptor reports, every byte hashed as it streams and
        decompressed into ``destination``. With ``remembered``, a file whose
        signature the verified-object cache holds is decompressed without being
        hashed, and one whose file key this handle read with the wrong digest is
        not read at all, answering ``read`` false: the caches answer
        classification. Without it every byte is read and hashed (ruling R40).

        A database that is absent raises `NotFoundError`; one that cannot be
        read, or that changes while it is read, `OriginFileUnreadableError`:
        every call that reads the origin's file, its descriptor's status and
        key before the read and after it and the key over its path among them.
        A ``destination`` that cannot be opened, written or closed raises
        `LocalFailureError`, naming no directory, the system's error its cause.
        """
        name = require_object_hash(checkpoint_id, what="checkpoint id")
        path = self.database_path(name)
        try:
            handle = open_regular(path)
        except (FileNotFoundError, NotADirectoryError) as exc:
            raise NotFoundError(
                f"the database of checkpoint {name} is not in the origin at "
                f"{self.root}"
            ) from exc
        except OSError as exc:
            raise unreadable_file(path, exc) from exc
        with handle:
            try:
                read = os.fstat(handle.fileno())
                key = file_key(read, handle.fileno())
            except OSError as exc:
                raise unreadable_file(path, exc) from exc
            signature = _signature(database.hash, read)
            known = False
            if remembered:
                if self._wrong_digests.get(database.hash) == key:
                    return DatabaseRead(False, None, False, signature, key)
                # Database bytes may be modified under the checkpoint's old
                # hash. Only the stronger database-source record authorizes
                # skipping a rehash, never an object signature alone.
                known = self.database_objects(name, database) is not None
            digest = hashlib.sha256()
            # The origin's file is read under its own handler; the
            # destination's open, writes and close are local work.
            with local_work():
                with open(destination, "wb") as writer:
                    decompression = Decompression(writer, database.raw_size)
                    while True:
                        try:
                            chunk = handle.read(_COPY_CHUNK)
                        except OSError as exc:
                            raise unreadable_file(path, exc) from exc
                        if not chunk:
                            break
                        if not known:
                            digest.update(chunk)
                        decompression.feed(chunk)
            try:
                moved = file_key(os.fstat(handle.fileno()), handle.fileno()) != key
            except OSError as exc:
                raise unreadable_file(path, exc) from exc
            if moved:
                raise unreadable_file(path, _changing(os.fspath(path)))
            try:
                current = os.stat(path)
                moved = current.st_dev != read.st_dev or file_key(current, path) != key
            except OSError as exc:
                raise unreadable_file(path, exc) from exc
            if moved:
                raise unreadable_file(path, _changing(os.fspath(path)))
        verified = known or self._verified_as(database.hash, digest.hexdigest(), read, key)[0]
        return DatabaseRead(verified, decompression.finish(), True, signature, key)

    def verify_database_bytes(
        self, checkpoint_id: str, database: CheckpointDatabase
    ) -> bool:
        """Whether the checkpoint's database resolves and its bytes, read now,
        hash to ``database.hash``, whatever the caches hold (ruling R40).

        Where they do, the file objects this handle holds for a database of
        that hash — at whatever file key they were recorded — are recorded at
        the key of the file it hashed, taken from the descriptor before the
        read, unless the record answers there already: bytes that hash to
        ``database.hash`` name the same objects. A handle that holds none
        records none.
        """
        name = require_object_hash(checkpoint_id, what="checkpoint id")
        held = self._database_names(name, database.hash)
        try:
            with open_regular(self.database_path(name)) as handle:
                read = os.fstat(handle.fileno())
                key = None if held is None else file_key(read, handle.fileno())
                digest = hashlib.file_digest(handle, "sha256").hexdigest()
        except OSError:
            return False
        if digest != database.hash:
            return False
        self._wrong_digests.pop(database.hash, None)
        self._remember((database.hash, read.st_size, read.st_mtime_ns))
        if held is not None and key is not None:
            self._keep_database_names(name, (database.hash, *key), held)
        return True

    # --- notes --------------------------------------------------------------

    def note_path(self, checkpoint_id: str) -> Path:
        """Where the note of ``checkpoint_id`` lives: ``notes/<checkpoint-id>.json``."""
        name = require_object_hash(checkpoint_id, what="checkpoint id")
        return self.root / NOTES_DIRNAME / f"{name}.json"

    def read_note(self, checkpoint_id: str) -> CheckpointNote:
        """The checkpoint's note: the empty note where the file is missing,
        cannot be read, or does not decode. Nothing waits on a note, so its
        absence and its damage read alike. The file is read again only once its
        key (`file_key`) has moved since this handle last read it, or this
        handle has edited it."""
        name = require_object_hash(checkpoint_id, what="checkpoint id")
        try:
            with open_regular(self.note_path(name)) as handle:
                key = file_key(os.fstat(handle.fileno()), handle.fileno())
                held = self._notes.get(name)
                if held is not None and held[0] == key:
                    return held[1]
                raw = handle.read()
        except OSError:
            return CheckpointNote()
        note = _decoded_note(raw)
        self._notes[name] = (key, note)
        return note

    def set_note(
        self,
        checkpoint_id: str,
        *,
        collaborator_name: str,
        label: str | None = None,
        message: str | None = None,
        at: str | None = None,
        owner: str | None = None,
    ) -> CheckpointNote:
        """Edit the checkpoint's note and return the note written.

        A field given takes its value, stripped, the time ``at`` — now where it
        is not given — and ``collaborator_name``; the empty string clears the
        field, its time and name recording the clearing. A field not given is
        left as the file holds it. The note is rewritten whole through a
        temporary sibling, named for ``owner`` where one is given, so no reader
        sees half of it, and the last write wins; the caller holds the origin's
        operation lock.
        """
        self._require_available()
        name = require_object_hash(checkpoint_id, what="checkpoint id")
        given = {"label": label, "message": message}
        if not is_text(collaborator_name) or not collaborator_name.strip():
            raise ValidationError("A note edit needs the editor's collaborator name.")
        if all(value is None for value in given.values()):
            raise ValidationError("A note edit sets a label, a message, or both.")
        for field_name, value in given.items():
            if value is not None and not is_text(value):
                raise ValidationError(
                    f"A note's {field_name} must be text that encodes as UTF-8."
                )
        try:
            held = S_ISREG(os.stat(self.checkpoint_path(name)).st_mode)
        except (FileNotFoundError, NotADirectoryError):
            held = False
        except OSError as exc:
            raise OriginUnavailableError(
                f"cannot read the checkpoints of the origin at {self.root}: {exc}"
            ) from exc
        if not held:
            raise NotFoundError(f"checkpoint {name} is not in the origin at {self.root}")
        when = at or utc_now()
        by = collaborator_name.strip()
        changes: dict[str, str] = {}
        for field_name, value in given.items():
            if value is not None:
                changes[field_name] = value.strip()
                changes[f"{field_name}_changed_at"] = when
                changes[f"{field_name}_changed_by"] = by
        note = replace(self._note_to_edit(name), **changes)
        # Whatever the write leaves, this handle's next read is of the file.
        self._notes.pop(name, None)
        try:
            write_durably(
                self.note_path(name), canonical_json(note_to_json(note)), owner=owner
            )
        except OSError as exc:
            raise OriginUnavailableError(
                f"cannot write the note of checkpoint {name} into the origin at "
                f"{self.root}: {exc}"
            ) from exc
        return note

    def _note_to_edit(self, name: str) -> CheckpointNote:
        """The note an edit starts from: what the file holds, the empty note
        where it is missing or does not decode. A file present that cannot be
        read still holds its fields, so the edit is refused rather than written
        over them."""
        path = self.note_path(name)
        try:
            with open_regular(path) as handle:
                raw = handle.read()
        except FileNotFoundError:
            return CheckpointNote()
        except OSError as exc:
            raise unreadable_file(path, exc) from exc
        return _decoded_note(raw)

    # --- what this handle has observed ------------------------------------

    def last_arrival(self, checkpoint_id: str) -> Arrival | None:
        """The last classification this handle produced for ``checkpoint_id``."""
        return self._arrivals.get(checkpoint_id)

    def arrival_source(self, checkpoint_id: str) -> tuple[Any, ...] | None:
        """The source version that produced this handle's last classification."""
        return self._arrival_sources.get(checkpoint_id)

    def note_arrival(self, arrival: Arrival, source: tuple[Any, ...]) -> None:
        """Record a classification as this handle's latest for its checkpoint."""
        self._arrivals[arrival.checkpoint_id] = arrival
        self._arrival_sources[arrival.checkpoint_id] = source

    def manifest_fault(
        self, checkpoint_id: str, key: _FileKey
    ) -> tuple[str, str] | None:
        """The manifest's prior fault while its captured source key holds."""
        held = self._manifest_faults.get(checkpoint_id)
        return (
            held[2]
            if held is not None and held[:2] == (self.identity().origin_id, key)
            else None
        )

    def note_manifest_fault(
        self, checkpoint_id: str, key: _FileKey, state: str, detail: str
    ) -> None:
        """Record a manifest fault against the key captured from its reader."""
        self._manifest_faults[checkpoint_id] = (self.identity().origin_id, key, (state, detail))

    def database_fault(self, checkpoint_id: str) -> tuple[str, str] | None:
        """The state and detail of a database of ``checkpoint_id`` that settled
        not well-formed (`invalid`), or whose rows name a family or an anchor
        kind this build does not know (`unsupported`), where its file still
        has the key it had then."""
        held = self._database_faults.get(checkpoint_id)
        if held is None:
            return None
        try:
            with open_regular(self.database_path(checkpoint_id)) as handle:
                key = file_key(os.fstat(handle.fileno()), handle.fileno())
        except OSError:
            return None
        return held[1] if held[0] == key else None

    def note_database_fault(
        self, checkpoint_id: str, key: _FileKey, state: str, detail: str
    ) -> None:
        """Record the state, `invalid` or `unsupported`, the database file of
        ``checkpoint_id`` at ``key`` settled into, with its detail."""
        self._database_faults[checkpoint_id] = (key, (state, detail))

    def database_objects(
        self, checkpoint_id: str, database: CheckpointDatabase
    ) -> tuple[str, ...] | None:
        """The file objects the checkpoint's database names, from a stat of its
        file and what was recorded of it: where this handle, or a process
        before it persisting the same record, verified the database at the
        signature it has now and read them from it; ``None`` otherwise."""
        name = require_object_hash(checkpoint_id, what="checkpoint id")
        try:
            stat = os.stat(self.database_path(name))
        except OSError:
            return None
        if not S_ISREG(stat.st_mode):
            return None
        try:
            signature = (database.hash, *file_key(stat, self.database_path(name)))
        except OSError:
            return None
        if self._objects_record is not None:
            return self._objects_record.read(name, signature)
        held = self._database_objects.get(name)
        return held[1] if held is not None and held[0] == signature else None

    def note_database_objects(
        self, checkpoint_id: str, read: DatabaseRead, object_hashes: Iterable[str]
    ) -> None:
        """Record the file objects the checkpoint's database, verified at
        ``read``'s file key, names: in the handle's record where it keeps one."""
        name = require_object_hash(checkpoint_id, what="checkpoint id")
        key = (read.signature.object_hash, *read.key)
        names = tuple(object_hashes)
        if self._objects_record is not None:
            self._objects_record.write(name, key, names)
        else:
            self._database_objects[name] = (key, names)
        # A database that verifies has no observation left to keep.
        with self._database_observations_lock:
            if self._observations_record is not None:
                self._observations_record.remove(name)
            self._database_observations.pop(name, None)

    def _database_names(
        self, checkpoint_id: str, database_hash: str
    ) -> tuple[str, ...] | None:
        """The file objects this handle holds for the checkpoint's database
        under ``database_hash``, whatever file key they were recorded at: in
        its record where it keeps one, for its own folder alone."""
        if self._objects_record is not None:
            return self._objects_record.read_names(checkpoint_id, database_hash)
        held = self._database_objects.get(checkpoint_id)
        return held[1] if held is not None and held[0][0] == database_hash else None

    def _keep_database_names(
        self, checkpoint_id: str, signature: _DatabaseSignature, names: tuple[str, ...]
    ) -> None:
        """Record ``names`` at ``signature`` unless the record answers there
        already."""
        if self._objects_record is not None:
            if self._objects_record.read(checkpoint_id, signature) is None:
                self._objects_record.write(checkpoint_id, signature, names)
            return
        held = self._database_objects.get(checkpoint_id)
        if held is None or held[0] != signature:
            self._database_objects[checkpoint_id] = (signature, names)

    def database_observation(
        self, checkpoint_id: str, key: _FileKey
    ) -> DatabaseObservation | None:
        """What classification observed of the checkpoint's database while it
        did not verify, where the database has the captured source key it
        had then. It combines the handle's observation and one another handle
        or process persisted for the same key."""
        return self._merge_database_observation(checkpoint_id, key)

    def note_database_observation(
        self, checkpoint_id: str, key: _FileKey, observation: DatabaseObservation
    ) -> None:
        """Record what classification observed of the checkpoint's database,
        at the captured source key, in memory and in the handle's record where
        the cache accepts the write."""
        self._merge_database_observation(checkpoint_id, key, observation)

    def _merge_database_observation(
        self, checkpoint_id: str, key: _FileKey, observation: DatabaseObservation | None = None,
    ) -> DatabaseObservation | None:
        name = require_object_hash(checkpoint_id, what="checkpoint id")
        with self._database_observations_lock:
            held = self._database_observations.get(name)
            local = held[1] if held is not None and held[0] == key else None
            record = self._observations_record
            saved = record.read(name, key) if record is not None else None
            candidates = [item for item in (local, saved, observation) if item is not None]
            if not candidates:
                return None
            earliest = min(item.first_seen_at for item in candidates)
            objects = next((item.objects for item in candidates if item.objects is not None), None)
            merged = DatabaseObservation(earliest, objects)
            self._database_observations[name] = (key, merged)
            if record is not None and saved != merged:
                record.write(name, key, merged)
            return merged

    def scratch_root(self) -> Path | None:
        """Where this handle's classification copies a database: beside its
        persisted verified-object record, the workspace's cache for the origin,
        or ``None`` for a handle that keeps no record."""
        return None if self._record is None else self._record.path.parent

    # --- availability -----------------------------------------------------

    def _require_available(self) -> None:
        try:
            held = (self.root / ORIGIN_FILE_NAME).is_file()
        except OSError as exc:
            raise OriginUnavailableError(
                f"cannot read the origin folder at {self.root}: {exc}"
            ) from exc
        if not held:
            raise OriginUnavailableError(f"no origin folder at {self.root}")


class DatabaseObservation(NamedTuple):
    """What classification observed of a checkpoint's database while it did not
    verify, at one key of its file: ``first_seen_at``, when a classification first
    saw that key, which the database's settle window is measured from; and
    ``objects``, the file objects it names, once it settled and read well-formed
    under another hash, ``None`` before."""

    first_seen_at: str
    objects: tuple[str, ...] | None = None


class DatabaseRead(NamedTuple):
    """What one read of a checkpoint's database found.

    ``verified``: its bytes hash to the manifest's `database.hash`, or its
    signature is one the verified-object cache holds. ``fault``: why they did
    not decompress whole into the destination, as one xz stream with nothing
    after it and no further than `database.raw_size`, or ``None`` where they
    did. ``read``: its bytes were read at all, which the failure memo spares a
    file it has read wrong. ``signature`` and ``key`` are the file's, taken
    from the descriptor before the read.
    """

    verified: bool
    fault: str | None
    read: bool
    signature: ObjectSignature
    key: _FileKey


class _VerifiedRecord:
    """The objects a workspace's processes have verified in one origin folder.

    `verified-objects.jsonl` under the workspace's cache for the origin: the
    folder it was recorded for, then one `[hash, size, mtime_ns]` per line. It
    is read once and appended in batches; a signature it holds answers only
    where the object's current signature is that one, as the in-process cache
    answers. A batch is appended only where the header of the file it is
    appended to names this folder, whatever this handle read earlier, and any
    other record is started again by replacing it whole: a handle bound to
    another folder, in this process or another, may have started it again
    since, and starting it again removes the `.objects` files that name
    another folder. A line that does not parse is ignored. It is a cache: a
    write that fails costs a rehash in a later process, not a verification
    here.
    """

    #: How many new signatures wait before they are appended.
    _BATCH = 256

    def __init__(
        self,
        path: Path,
        folder: Path,
        objects: _DatabaseObjectsFiles,
        observations: _DatabaseObservationFiles,
    ) -> None:
        self.path = path
        self._objects = objects
        self._observations = observations
        self.folder = str(folder.absolute())
        self.loaded = False
        self._lock = threading.Lock()
        self._pending: list[tuple[str, int, int]] = []

    def load(self) -> set[tuple[str, int, int]]:
        with self._lock:
            if self.loaded:
                return set()
            self.loaded = True
        try:
            lines = self.path.read_text(encoding="utf-8").splitlines()
        except (OSError, UnicodeDecodeError):
            return set()
        if not lines or not self._names_this_folder(lines[0]):
            return set()
        signatures: set[tuple[str, int, int]] = set()
        for line in lines[1:]:
            try:
                name, size, mtime_ns = json.loads(line)
            except (ValueError, TypeError):
                continue
            if (
                is_object_hash(name)
                and isinstance(size, int)
                and isinstance(mtime_ns, int)
                and not isinstance(size, bool)
                and not isinstance(mtime_ns, bool)
            ):
                signatures.add((name, size, mtime_ns))
        return signatures

    def add(self, signature: tuple[str, int, int]) -> None:
        with self._lock:
            self._pending.append(signature)
            if len(self._pending) < self._BATCH:
                return
        self.flush()

    def flush(self) -> None:
        with self._lock:
            pending, self._pending = self._pending, []
        if not pending:
            return
        lines = "".join(json.dumps(list(signature)) + "\n" for signature in pending)
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            if not self._append(lines.encode("utf-8")):
                self._start(lines.encode("utf-8"))
        except OSError:
            return

    def _append(self, lines: bytes) -> bool:
        """Append ``lines`` where the record's header names this folder.

        The header is read from the descriptor the lines are appended through:
        a record another handle starts again is a new file, so what this one
        read is what it appends to.
        """
        try:
            descriptor = os.open(
                self.path, os.O_RDWR | os.O_APPEND | getattr(os, "O_BINARY", 0)
            )
        except FileNotFoundError:
            return False
        with open(descriptor, "a+b") as handle:
            handle.seek(0)
            if not self._names_this_folder(handle.readline()):
                return False
            handle.write(lines)
        return True

    def _start(self, lines: bytes) -> None:
        """Start the record again, for this folder, by replacing it whole."""
        header = (json.dumps({"folder": self.folder}) + "\n").encode("utf-8")
        temporary = self.path.parent / f".{self.path.name}.{uuid4().hex[:8]}.tmp"
        try:
            temporary.write_bytes(header + lines)
            os.replace(temporary, self.path)
        except BaseException:
            # A directory that cannot be searched refuses the removal too; the
            # write's own error is the one that leaves.
            with contextlib.suppress(OSError):
                temporary.unlink(missing_ok=True)
            raise
        self._objects.remove_other_folders()
        self._observations.remove_other_folders()

    def _names_this_folder(self, line: str | bytes) -> bool:
        try:
            header = json.loads(line)
        except ValueError:
            return False
        return isinstance(header, Mapping) and header.get("folder") == self.folder


class _DatabaseObjectsFiles:
    """The file objects each database verified in one origin folder names, one
    file per checkpoint beside the verified-object record:
    `<checkpoint-id>.objects`, holding the SHA-256 of the folder's path, the
    database's hash and file key it was verified at in a versioned JSON header,
    then a newline and the
    raw 32-byte digest of each object it names.

    A file answers only for the handle's folder and while the database has the
    signature it records, and a database verified at another signature
    replaces it. Each file is written whole and put in place by a rename, so a
    reader sees one writer's file or another's. It is a cache: a write that
    fails costs a reread of the database in a later classification.
    """

    _VERSION = 2

    def __init__(self, directory: Path, folder: Path) -> None:
        self.directory = directory
        self._folder = hashlib.sha256(
            str(folder.absolute()).encode("utf-8", "surrogateescape")
        ).hexdigest()

    def _path(self, checkpoint_id: str) -> Path:
        return self.directory / f"{checkpoint_id}{DATABASE_OBJECTS_SUFFIX}"

    def read(
        self, checkpoint_id: str, signature: _DatabaseSignature
    ) -> tuple[str, ...] | None:
        held = self._held(checkpoint_id)
        if held is None or held[0] != list(signature):
            return None
        return held[1]

    def read_names(self, checkpoint_id: str, database_hash: str) -> tuple[str, ...] | None:
        """The objects the file names for a database of ``database_hash``,
        whatever file key it records."""
        held = self._held(checkpoint_id)
        if held is None or not held[0] or held[0][0] != database_hash:
            return None
        return held[1]

    def _held(self, checkpoint_id: str) -> tuple[list[Any], tuple[str, ...]] | None:
        """The file's recorded signature and objects, where it parses and names
        the handle's folder at this record's version."""
        try:
            held = self._path(checkpoint_id).read_bytes()
        except OSError:
            return None
        raw_header, separator, objects = held.partition(b"\n")
        if not separator or len(objects) % 32:
            return None
        try:
            header = json.loads(raw_header)
        except (ValueError, RecursionError):
            return None
        if not isinstance(header, Mapping) or (
            header.get("version") != self._VERSION
            or header.get("folder") != self._folder
            or not isinstance(header.get("signature"), list)
        ):
            return None
        names = tuple(objects[at : at + 32].hex() for at in range(0, len(objects), 32))
        return header["signature"], names

    def write(
        self, checkpoint_id: str, signature: _DatabaseSignature, names: tuple[str, ...]
    ) -> None:
        # JSON preserves Windows' up-to-128-bit inode and the full fallback digest.
        payload = canonical_json({
            "version": self._VERSION, "folder": self._folder, "signature": list(signature),
        }) + b"\n" + b"".join(bytes.fromhex(name) for name in names)
        path = self._path(checkpoint_id)
        temporary = self.directory / f".{path.name}.{uuid4().hex[:8]}.tmp"
        try:
            self.directory.mkdir(parents=True, exist_ok=True)
            temporary.write_bytes(payload)
            os.replace(temporary, path)
        except OSError:
            # A directory that cannot be searched refuses the removal as well.
            with contextlib.suppress(OSError):
                temporary.unlink(missing_ok=True)

    def remove_other_folders(self) -> None:
        """Remove each file that names another folder than the handle's."""
        try:
            entries = list(os.scandir(self.directory))
        except OSError:
            return
        for entry in entries:
            name = entry.name.removesuffix(DATABASE_OBJECTS_SUFFIX)
            if name == entry.name or not is_object_hash(name):
                continue
            try:
                with open(entry.path, "rb") as handle:
                    header = json.loads(handle.readline(4096))
                if not isinstance(header, Mapping) or header.get("folder") != self._folder:
                    os.unlink(entry.path)
            except (ValueError, RecursionError):
                try:
                    os.unlink(entry.path)
                except OSError:
                    pass
            except OSError:
                continue


class _DatabaseObservationFiles:
    """What classification observed of each database that does not verify in
    one origin folder, one file per checkpoint beside the verified-object record:
    `<checkpoint-id>.unverified`, a JSON object naming the folder by the SHA-256
    of its path, the database file's key, the time that key was first seen, and
    the file objects the database names once it settled and read well-formed.

    A file answers only for the handle's folder and while the database file has
    the key it records. Each file is written whole and put in place by a rename,
    so a reader sees one writer's file or another's. It is a cache: a write that
    fails costs a window started again, or a reread of the database, in a later
    classification.
    """

    _VERSION = 2

    def __init__(self, directory: Path, folder: Path) -> None:
        self.directory = directory
        self._folder = hashlib.sha256(
            str(folder.absolute()).encode("utf-8", "surrogateescape")
        ).hexdigest()

    def _path(self, checkpoint_id: str) -> Path:
        return self.directory / f"{checkpoint_id}{DATABASE_OBSERVATION_SUFFIX}"

    def read(self, checkpoint_id: str, key: _FileKey) -> DatabaseObservation | None:
        try:
            payload = json.loads(self._path(checkpoint_id).read_bytes())
        except (OSError, ValueError, RecursionError):
            return None
        if not isinstance(payload, Mapping) or (
            payload.get("version") != self._VERSION or payload.get("folder") != self._folder
        ):
            return None
        held = payload.get("key")
        if (
            not isinstance(held, list)
            or len(held) != 5
            or not all(isinstance(held[at], int) and not isinstance(held[at], bool) for at in (0, 1, 2, 4))
            or held[3] not in ("ctime_ns", "windows_change_100ns", "sha256")
            or tuple(held) != tuple(key)
        ):
            return None
        first_seen_at = payload.get("first_seen_at")
        if not is_text(first_seen_at) or not _is_note_time(first_seen_at):
            return None
        objects = payload.get("objects")
        if objects is None:
            return DatabaseObservation(first_seen_at)
        if not isinstance(objects, list) or not all(is_object_hash(name) for name in objects):
            return None
        return DatabaseObservation(first_seen_at, tuple(objects))

    def write(self, checkpoint_id: str, key: _FileKey, observation: DatabaseObservation) -> None:
        payload = json.dumps(
            {
                "version": self._VERSION,
                "folder": self._folder,
                "key": list(key),
                "first_seen_at": observation.first_seen_at,
                "objects": None if observation.objects is None else list(observation.objects),
            }
        ).encode("utf-8")
        path = self._path(checkpoint_id)
        temporary = self.directory / f".{path.name}.{uuid4().hex[:8]}.tmp"
        try:
            self.directory.mkdir(parents=True, exist_ok=True)
            temporary.write_bytes(payload)
            os.replace(temporary, path)
        except OSError:
            # A directory that cannot be searched refuses the removal as well.
            with contextlib.suppress(OSError):
                temporary.unlink(missing_ok=True)

    def remove(self, checkpoint_id: str) -> None:
        try:
            self._path(checkpoint_id).unlink(missing_ok=True)
        except OSError:
            return

    def remove_other_folders(self) -> None:
        """Remove each file that names another folder than the handle's."""
        try:
            entries = list(os.scandir(self.directory))
        except OSError:
            return
        for entry in entries:
            name = entry.name.removesuffix(DATABASE_OBSERVATION_SUFFIX)
            if name == entry.name or not is_object_hash(name):
                continue
            try:
                payload = json.loads(Path(entry.path).read_bytes())
            except (OSError, ValueError, RecursionError):
                payload = None
            if isinstance(payload, Mapping) and payload.get("folder") == self._folder:
                continue
            try:
                os.unlink(entry.path)
            except OSError:
                continue


# --- the manifest codec ---------------------------------------------------


def manifest_bytes(manifest: Manifest) -> bytes:
    """The canonical-JSON bytes that are a checkpoint's content."""
    return canonical_json(manifest_to_json(manifest))


def checkpoint_id_for(manifest: Manifest) -> str:
    """The identity ``manifest``'s bytes hash to."""
    return _object_hash(manifest_bytes(manifest))


def _require_format_version(payload: Mapping[str, Any]) -> None:
    """Refuse a manifest at any format version but this build's.

    The format is at version `SHARING_FORMAT_VERSION`, the only one this build
    reads: a checkpoint at any other version is unsupported, and a higher one
    is from a build the receiver has not updated to yet.
    """
    from . import SHARING_FORMAT_VERSION

    version = payload.get("format_version")
    if not isinstance(version, int) or isinstance(version, bool):
        raise CheckpointInvalidError(
            f"a manifest's 'format_version' must be an integer: {version!r}"
        )
    if version > SHARING_FORMAT_VERSION:
        raise CheckpointUnsupportedError(
            f"checkpoint format version {version} is newer than this build's "
            f"{SHARING_FORMAT_VERSION}"
        )
    if version != SHARING_FORMAT_VERSION:
        raise CheckpointUnsupportedError(
            f"checkpoint format version {version} is not supported by this build"
        )


def parse_checkpoint(checkpoint_id: str, raw: bytes) -> Manifest:
    """Decode a stored manifest's bytes, verified against ``checkpoint_id``.

    Raises ``CheckpointInvalidError`` when the bytes do not hash to the id, do
    not parse, are structurally wrong, or are not the canonical JSON of the
    manifest they decode to, and ``CheckpointUnsupportedError`` when they need
    semantics this build does not have. The format version and the names this
    build does not know are decided before the bytes are compared, so a later
    build's manifest stays unsupported.
    """
    if _object_hash(raw) != checkpoint_id:
        raise CheckpointInvalidError(
            f"checkpoint {checkpoint_id} does not hash to its name"
        )
    try:
        payload = json.loads(raw)
    except (ValueError, RecursionError) as exc:
        # Nesting too deep for the decoder is bytes that do not parse, like any
        # other: one such file must not take down the origin's history.
        raise CheckpointInvalidError(
            f"checkpoint {checkpoint_id} does not parse"
        ) from exc
    if not isinstance(payload, Mapping):
        raise CheckpointInvalidError(f"checkpoint {checkpoint_id} is not an object")
    _require_format_version(payload)
    try:
        manifest = manifest_from_json(payload)
    except ValidationError as exc:
        raise CheckpointInvalidError(
            f"checkpoint {checkpoint_id} is malformed: {exc}"
        ) from exc
    # The bytes are the checkpoint's identity, so a decoded manifest is the one
    # stored only where it encodes back to exactly them; one the encoder refuses
    # is no such manifest either.
    try:
        canonical = manifest_bytes(manifest) == raw
    except ValidationError:
        canonical = False
    if not canonical:
        raise CheckpointInvalidError(
            # The refusal of a manifest whose bytes are not its canonical encoding.
            f"checkpoint {checkpoint_id} is not the canonical encoding of its manifest"
        )
    return manifest


def manifest_to_json(manifest: Manifest) -> dict[str, Any]:
    """Encode a manifest into its on-disk shape, sorted as the contract orders it."""
    _validate_provenance_roles(manifest.provenance)
    return {
        "format_version": _require_int(manifest.format_version, "format_version"),
        "origin": _require_text(manifest.origin, "origin"),
        "collaborator_name": _require_text(
            manifest.collaborator_name, "collaborator_name"
        ),
        "created_at": _require_text(manifest.created_at, "created_at"),
        "scope": sorted(_require_scope(manifest.scope)),
        "created_with": {
            "backend": _require_text(manifest.created_with.backend, "created_with.backend"),
            "frontend": (
                None
                if manifest.created_with.frontend is None
                else _require_text(manifest.created_with.frontend, "created_with.frontend")
            ),
        },
        "database": {
            "hash": require_object_hash(manifest.database.hash, what="database.hash"),
            "size": _require_count(manifest.database.size, "database.size"),
            "raw_size": _require_count(manifest.database.raw_size, "database.raw_size"),
            "schema_version": _require_count(
                manifest.database.schema_version, "database.schema_version"
            ),
        },
        "settings": {
            family: dict(payload) for family, payload in sorted(manifest.settings.items())
        },
        "provenance": [
            _provenance_to_json(entry)
            for entry in sorted(manifest.provenance, key=lambda entry: entry.source)
        ],
    }


def manifest_from_json(payload: Mapping[str, Any]) -> Manifest:
    """Decode a manifest's on-disk shape.

    Strict in both directions: a manifest this build would not have written is a
    structural fault, so a decoded checkpoint re-encodes to the identity it was
    stored under and a caller that checks `checkpoint_id_for` against the name it
    read from is looking at the checkpoint it thinks it is.
    """
    if not isinstance(payload, Mapping):
        raise ValidationError("a manifest must be an object")
    missing = [key for key in _MANIFEST_KEYS if key not in payload]
    if missing:
        raise ValidationError(
            f"a manifest requires {', '.join(repr(key) for key in missing)}"
        )
    unexpected = set(payload) - set(_MANIFEST_KEYS)
    if unexpected:
        raise ValidationError(
            f"a manifest carries no "
            f"{', '.join(repr(key) for key in sorted(unexpected))}"
        )
    scope = _scope_from_json(payload["scope"])
    return Manifest(
        format_version=_require_int(payload["format_version"], "format_version"),
        origin=_require_text(payload["origin"], "origin"),
        collaborator_name=_require_text(
            payload["collaborator_name"], "collaborator_name"
        ),
        created_at=_require_text(payload["created_at"], "created_at"),
        created_with=_created_with_from_json(payload["created_with"]),
        database=_database_from_json(payload["database"]),
        scope=scope,
        settings=_settings_from_json(payload["settings"], scope),
        provenance=_provenance_from_json(payload["provenance"]),
    )


# --- encoding helpers -----------------------------------------------------


def _require_count(value: Any, what: str) -> int:
    """A non-negative integer."""
    number = _require_int(value, what)
    if number < 0:
        raise ValidationError(f"{what} must not be negative: {number!r}")
    return number


def _provenance_to_json(entry: ProvenanceEntry) -> dict[str, Any]:
    if entry.kind not in _PROVENANCE_KINDS:
        raise ValidationError(
            f"a provenance entry's kind is one of "
            f"{', '.join(sorted(_PROVENANCE_KINDS))}: {entry.kind!r}"
        )
    payload = {
        "source": require_object_hash(entry.source, what="a provenance source"),
        "kind": entry.kind,
        "order": _require_count(entry.order, "a provenance order"),
        "scope": sorted(_require_scope(entry.scope)),
        "units": [
            _disposition_to_json(unit)
            for unit in sorted(
                entry.units, key=lambda unit: (unit.unit.family, unit.unit.unit_id)
            )
        ],
    }
    if entry.adopted_scope is not None:
        payload.update(adopted_scope=sorted(_require_scope(entry.adopted_scope)),
                       considered_scope=sorted(_require_scope(entry.considered_scope or ())),
                       considered_kind=entry.considered_kind)
    return payload


def _validate_provenance_roles(entries: Sequence[ProvenanceEntry]) -> None:
    """Local publication roles, independent of any ancestor's arrival."""
    from .families import SCOPE_KEY_BY_FAMILY
    for entry in entries:
        _require_count(entry.order, "a provenance order")
    zero = [entry for entry in entries if entry.order == 0]
    if len(zero) > 1 or any(entry.kind != "full" or entry.units for entry in zero):
        raise ValidationError("zero order names one event-free adopted source")
    if len(zero) + sum(entry.adopted_scope is not None for entry in entries) > 1:
        raise ValidationError("a publication has at most one adopted source")
    positive = [entry.order for entry in entries if entry.order]
    if len(positive) != len(set(positive)):
        raise ValidationError("consideration orders are unique within a publication")
    if set(positive) != set(range(1, len(positive) + 1)):
        raise ValidationError("consideration orders are dense within a publication")
    for entry in entries:
        roles = (entry.adopted_scope, entry.considered_scope, entry.considered_kind)
        if any(role is not None for role in roles):
            if (any(role is None for role in roles) or entry.kind != "full" or entry.order == 0
                or not is_text(entry.considered_kind) or entry.considered_kind not in _PROVENANCE_KINDS
                or set(entry.scope) != set(entry.adopted_scope or ()) | set(entry.considered_scope or ())):
                raise ValidationError("a merged provenance entry preserves its adopted and considered coverage")
        decided_scope = entry.considered_scope if entry.adopted_scope is not None else entry.scope
        for disposition in entry.units:
            key = SCOPE_KEY_BY_FAMILY.get(disposition.unit.family)
            if key is not None and key not in (decided_scope or ()):
                raise ValidationError("a provenance disposition lies within its considered scope")


def _disposition_to_json(unit: UnitDisposition) -> dict[str, Any]:
    if unit.disposition not in _DISPOSITIONS:
        raise ValidationError(
            f"a disposition is one of {', '.join(sorted(_DISPOSITIONS))}: "
            f"{unit.disposition!r}"
        )
    payload: dict[str, Any] = {
        "family": _require_text(unit.unit.family, "a disposition's family"),
        "id": _require_text(unit.unit.unit_id, "a disposition's id"),
        "disposition": unit.disposition,
    }
    substitutions = [
        {
            "family": _require_text(event.member_family, "a substitution's family"),
            "from": _require_text(event.source_ref, "a substitution's from"),
            "to": _require_text(event.local_ref, "a substitution's to"),
        }
        for event in unit.events
        if event.kind == "substitution"
    ]
    removals = [
        {
            "family": _require_text(event.member_family, "a removal's family"),
            "id": _require_text(event.source_ref, "a removal's id"),
            "decision": _require_removal_decision(event.decision),
        }
        for event in unit.events
        if event.kind == "removal"
    ]
    unknown = {
        event.kind for event in unit.events if event.kind not in {"substitution", "removal"}
    }
    if unknown:
        raise ValidationError(
            f"unknown identity event kind: {', '.join(sorted(map(repr, unknown)))}"
        )
    if substitutions:
        payload["substitutions"] = sorted(
            substitutions, key=lambda row: (row["family"], row["from"])
        )
    if removals:
        payload["removals"] = sorted(
            removals, key=lambda row: (row["family"], row["id"])
        )
    return payload


def _require_int(value: Any, what: str) -> int:
    if not isinstance(value, int) or isinstance(value, bool):
        raise ValidationError(f"{what} must be an integer: {value!r}")
    return value


def _require_text(value: Any, what: str) -> str:
    if not is_text(value) or not value:
        raise ValidationError(f"{what} must be a non-empty string: {value!r}")
    return value


def _require_relative_path(value: Any, what: str) -> str:
    """A stored path: writable text inside the tree it is relative to."""
    text = _require_text(value, what)
    if not is_contained_path(text):
        raise ValidationError(f"{what} is writable text inside its anchor: {text!r}")
    return text


def _require_removal_decision(value: Any) -> str:
    if value not in _REMOVAL_DECISIONS:
        raise ValidationError(
            f"a removal's decision is one of "
            f"{', '.join(sorted(_REMOVAL_DECISIONS))}: {value!r}"
        )
    return value


def _require_scope(scope: Sequence[Any]) -> tuple[str, ...]:
    keys = tuple(scope)
    unknown = [key for key in keys if key not in _SCOPE_KEYS]
    if unknown:
        raise ValidationError(
            f"unknown scope key: {', '.join(repr(key) for key in unknown)}"
        )
    return keys


# --- decoding helpers -----------------------------------------------------


def _scope_from_json(payload: Any) -> tuple[ScopeKey, ...]:
    if not isinstance(payload, list):
        raise ValidationError(f"a manifest's scope must be an array: {payload!r}")
    for key in payload:
        if not is_text(key):
            raise ValidationError(f"a scope key must be a string: {key!r}")
        if key not in _SCOPE_KEYS:
            raise CheckpointUnsupportedError(f"unknown scope key: {key!r}")
    _require_ordered(payload, list(payload), "a manifest's scope")
    return tuple(payload)  # type: ignore[arg-type]


def _require_ordered(values: Sequence[Any], keys: Sequence[Any], what: str) -> None:
    """Refuse an array that is not in the order the Ordering section fixes.

    Order is part of the bytes the checkpoint id hashes, so an array out of
    order is a manifest this build would not have written.
    """
    if list(keys) != sorted(keys):
        raise ValidationError(f"{what} is sorted: {list(values)!r}")
    if len(set(map(repr, keys))) != len(keys):
        raise ValidationError(f"{what} names each member once: {list(values)!r}")


def _require_entry(row: Any, container: str, keys: tuple[str, ...]) -> Mapping[str, Any]:
    if not isinstance(row, Mapping):
        raise ValidationError(f"a {container} entry must be an object: {row!r}")
    missing = [key for key in keys if key not in row]
    if missing:
        raise ValidationError(
            f"a {container} entry requires "
            f"{', '.join(repr(key) for key in missing)}"
        )
    unexpected = set(row) - set(keys)
    if unexpected:
        raise ValidationError(
            f"a {container} entry carries no "
            f"{', '.join(repr(key) for key in sorted(unexpected))}"
        )
    return row


def _created_with_from_json(payload: Any) -> CreatedWith:
    row = _require_entry(payload, "created_with", ("backend", "frontend"))
    frontend = row["frontend"]
    return CreatedWith(
        backend=_require_text(row["backend"], "created_with.backend"),
        frontend=(
            None if frontend is None else _require_text(frontend, "created_with.frontend")
        ),
    )


def _database_from_json(payload: Any) -> CheckpointDatabase:
    """The manifest's record of its database; a schema version above this
    build's is one it cannot read yet."""
    row = _require_entry(payload, "database", ("hash", "size", "raw_size", "schema_version"))
    schema_version = _require_count(row["schema_version"], "database.schema_version")
    database = CheckpointDatabase(
        hash=require_object_hash(row["hash"], what="database.hash"),
        size=_require_count(row["size"], "database.size"),
        raw_size=_require_count(row["raw_size"], "database.raw_size"),
        schema_version=schema_version,
    )
    if schema_version > SCHEMA_VERSION:
        raise CheckpointUnsupportedError(
            f"the checkpoint's database is at schema version {schema_version}, "
            f"above this build's {SCHEMA_VERSION}"
        )
    return database


def _settings_from_json(
    payload: Any, scope: Sequence[str]
) -> dict[str, dict[str, Any]]:
    """The settings families' payloads: one of each family the scope carries,
    a family that has no scope key among them, and each one its family's
    `deserialize` accepts."""
    from .families import FAMILY_NAMES, SCOPE_KEY_BY_FAMILY, SETTINGS_FAMILIES, family_for

    if not isinstance(payload, Mapping):
        raise ValidationError("a manifest's settings must be an object")
    for family in payload:
        if not is_text(family):
            raise ValidationError(f"a family name must be a string: {family!r}")
        if family not in FAMILY_NAMES:
            raise CheckpointUnsupportedError(f"unknown family: {family!r}")
        if family not in SETTINGS_FAMILIES:
            raise ValidationError(
                f"the {family} family is not a settings family, so it does not "
                "belong in settings"
            )
    settings: dict[str, dict[str, Any]] = {}
    for family in SETTINGS_FAMILIES:
        key = SCOPE_KEY_BY_FAMILY.get(family)
        carried = key is None or key in scope
        if family not in payload:
            if carried:
                raise ValidationError(
                    # The refusal of a manifest without a settings family its scope carries.
                    f"a manifest's settings lack the {family} family"
                )
            continue
        if not carried:
            raise ValidationError(
                f"a manifest's settings carry the {family} family, which its scope "
                "does not"
            )
        unit = payload[family]
        if not isinstance(unit, Mapping):
            raise ValidationError(f"settings[{family!r}] must be an object")
        # A string that does not encode as UTF-8 is ill-typed wherever it is.
        canonical_json(unit)
        family_for(family).deserialize(unit)
        settings[family] = dict(unit)
    return settings


def _provenance_from_json(payload: Any) -> tuple[ProvenanceEntry, ...]:
    if not isinstance(payload, list):
        raise ValidationError("a manifest's provenance must be an array")
    entries = []
    for row in payload:
        merged = isinstance(row, Mapping) and "adopted_scope" in row
        keys = ("source", "kind", "scope", "units", "order")
        if merged:
            keys += ("adopted_scope", "considered_scope", "considered_kind")
        row = _require_entry(row, "provenance", keys)
        kind = row["kind"]
        if not is_text(kind):
            raise ValidationError(f"a provenance entry's kind must be a string: {kind!r}")
        if kind not in _PROVENANCE_KINDS:
            raise CheckpointUnsupportedError(f"unknown provenance kind: {kind!r}")
        considered_kind = row["considered_kind"] if merged else None
        if merged:
            if not is_text(considered_kind):
                raise ValidationError(
                    f"a provenance entry's considered kind must be a string: {considered_kind!r}"
                )
            if considered_kind not in _PROVENANCE_KINDS:
                raise CheckpointUnsupportedError(
                    f"unknown provenance kind: {considered_kind!r}"
                )
        units = row["units"]
        if not isinstance(units, list):
            raise ValidationError("a provenance entry's units must be an array")
        entries.append(
            ProvenanceEntry(
                source=require_object_hash(row["source"], what="a provenance source"),
                kind=kind,  # type: ignore[arg-type]
                scope=_scope_from_json(row["scope"]),
                units=_dispositions_from_json(units),
                order=_require_count(row["order"], "a provenance order"),
                adopted_scope=_scope_from_json(row["adopted_scope"]) if merged else None,
                considered_scope=_scope_from_json(row["considered_scope"]) if merged else None,
                considered_kind=considered_kind,
            )
        )
    _require_ordered(
        entries, [entry.source for entry in entries], "a manifest's provenance"
    )
    _validate_provenance_roles(entries)
    return tuple(entries)


def _dispositions_from_json(payload: Sequence[Any]) -> tuple[UnitDisposition, ...]:
    dispositions = [_disposition_from_json(unit) for unit in payload]
    _require_ordered(
        dispositions,
        [(unit.unit.family, unit.unit.unit_id) for unit in dispositions],
        "a provenance entry's units",
    )
    return tuple(dispositions)


def _disposition_from_json(payload: Any) -> UnitDisposition:
    if not isinstance(payload, Mapping):
        raise ValidationError(f"a unit disposition must be an object: {payload!r}")
    unexpected = set(payload) - {
        "family",
        "id",
        "disposition",
        "substitutions",
        "removals",
    }
    if unexpected:
        raise ValidationError(
            f"a unit disposition carries no "
            f"{', '.join(repr(key) for key in sorted(unexpected))}"
        )
    for key in ("family", "id", "disposition"):
        if key not in payload:
            raise ValidationError(f"a unit disposition requires {key!r}")
    unit = UnitRef(
        family=_require_family(payload["family"], "a disposition's family"),
        unit_id=_require_text(payload["id"], "a disposition's id"),
    )
    disposition = payload["disposition"]
    if not is_text(disposition):
        raise ValidationError(f"a disposition must be a string: {disposition!r}")
    if disposition not in _DISPOSITIONS:
        raise CheckpointUnsupportedError(f"unknown disposition: {disposition!r}")
    substitutions: list[IdentityEvent] = []
    for raw in _event_rows(payload, "substitutions"):
        row = _require_entry(raw, "substitution", ("family", "from", "to"))
        substitutions.append(
            IdentityEvent(
                kind="substitution",
                member_family=_require_family(row["family"], "a substitution's family"),
                source_ref=_require_text(row["from"], "a substitution's from"),
                local_ref=_require_text(row["to"], "a substitution's to"),
            )
        )
    _require_ordered(
        substitutions,
        [(event.member_family, event.source_ref) for event in substitutions],
        "a unit disposition's 'substitutions'",
    )
    removals: list[IdentityEvent] = []
    for raw in _event_rows(payload, "removals"):
        row = _require_entry(raw, "removal", ("family", "id", "decision"))
        decision = row["decision"]
        if not is_text(decision):
            raise ValidationError(f"a removal's decision must be a string: {decision!r}")
        if decision not in _REMOVAL_DECISIONS:
            raise CheckpointUnsupportedError(f"unknown removal decision: {decision!r}")
        removals.append(
            IdentityEvent(
                kind="removal",
                member_family=_require_family(row["family"], "a removal's family"),
                source_ref=_require_text(row["id"], "a removal's id"),
                decision=decision,  # type: ignore[arg-type]
            )
        )
    _require_ordered(
        removals,
        [(event.member_family, event.source_ref) for event in removals],
        "a unit disposition's 'removals'",
    )
    return UnitDisposition(
        unit=unit,
        disposition=disposition,  # type: ignore[arg-type]
        events=tuple(substitutions) + tuple(removals),
    )


def _require_family(value: Any, what: str) -> str:
    """A family name a provenance entry uses: text, and one this build knows."""
    from .families import FAMILY_NAMES

    family = _require_text(value, what)
    if family not in FAMILY_NAMES:
        raise CheckpointUnsupportedError(f"unknown family: {family!r}")
    return family


def _event_rows(payload: Mapping[str, Any], key: str) -> list[Any]:
    if key not in payload:
        return []
    rows = payload[key]
    if not isinstance(rows, list):
        raise ValidationError(f"a unit disposition's {key!r} must be an array")
    if not rows:
        raise ValidationError(f"a unit disposition's {key!r} is absent when empty")
    return rows


# --- the note codec -------------------------------------------------------


def note_to_json(note: CheckpointNote) -> dict[str, Any]:
    """A note in its file's shape."""
    payload: dict[str, Any] = {"format_version": NOTE_FORMAT_VERSION}
    for field_name in _NOTE_FIELDS:
        payload[field_name] = getattr(note, field_name)
        payload[f"{field_name}_changed_at"] = getattr(note, f"{field_name}_changed_at")
        payload[f"{field_name}_changed_by"] = getattr(note, f"{field_name}_changed_by")
    return payload


def note_from_json(payload: Mapping[str, Any]) -> CheckpointNote:
    """Decode a note file's shape; ``ValidationError`` for any other: another
    format version, or a field absent, of another type, or text that does not
    encode as UTF-8. A field whose time is not a timestamp in the manifest's
    form decodes as never set, so every time a reader compares is one."""
    if not isinstance(payload, Mapping):
        raise ValidationError("a note is a JSON object")
    version = payload.get("format_version")
    if (
        not isinstance(version, int)
        or isinstance(version, bool)
        or version != NOTE_FORMAT_VERSION
    ):
        raise ValidationError(f"a note's format_version is {NOTE_FORMAT_VERSION}")
    values: dict[str, Any] = {}
    for field_name in _NOTE_FIELDS:
        if not is_text(payload.get(field_name)):
            raise ValidationError(f"a note's {field_name} is text")
        values[field_name] = payload[field_name]
        for key in (f"{field_name}_changed_at", f"{field_name}_changed_by"):
            if key not in payload or not (payload[key] is None or is_text(payload[key])):
                raise ValidationError(f"a note's {key} is text or null")
            values[key] = payload[key]
        changed_at = values[f"{field_name}_changed_at"]
        if changed_at is not None and not _is_note_time(changed_at):
            values[field_name] = ""
            values[f"{field_name}_changed_at"] = None
            values[f"{field_name}_changed_by"] = None
    return CheckpointNote(**values)


def _decoded_note(raw: bytes) -> CheckpointNote:
    """A note file's bytes as a note, the empty note where they do not decode.

    A note is the one kind of file collaborators rewrite freely, so its bytes
    are whatever someone put there: nesting too deep for the decoder is a file
    that does not parse like any other.
    """
    try:
        return note_from_json(json.loads(raw))
    except (ValueError, RecursionError, ValidationError):
        return CheckpointNote()


def _is_note_time(value: str) -> bool:
    """Whether ``value`` is a timestamp in the manifest's `created_at` form."""
    if _NOTE_TIME.fullmatch(value) is None:
        return False
    try:
        datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        return False
    return True


# --- durable writes -------------------------------------------------------


def _object_hash(payload: bytes) -> str:
    """The module-local alias, so a parameter named ``object_hash`` may shadow."""
    return object_hash(payload)


def write_durably(
    path: Path, payload: bytes, *, owner: str | None = None
) -> os.stat_result:
    """Write ``payload`` at ``path`` so a reader never sees it half-written, and
    return the written file's own stat, taken before it was placed.

    A temporary sibling, named for ``owner`` where one is given, fsynced, then
    :func:`os.replace` into place, then the directory fsynced, and the
    directory holding each directory the write made — the order that makes an
    object durably available before the manifest that names it can be written.
    """
    directory = path.parent
    gained = make_directories(directory)
    temporary = _temporary_copy(path, owner)
    try:
        with open(temporary, "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
            written = os.fstat(handle.fileno())
        os.replace(temporary, path)
    except BaseException:
        with contextlib.suppress(OSError):
            temporary.unlink(missing_ok=True)
        raise
    fsync_directories((directory, *gained))
    return written


def _create_durably(path: Path, payload: bytes) -> None:
    """Publish a complete, durable new file without replacing any existing entry.

    Publishing the fsynced temporary sibling is the exclusive publication point:
    concurrent creators cannot both claim the immutable origin identity. A
    failure after publication leaves that identity intact rather than deleting
    a winner another creator may already have observed.
    """
    temporary = path.parent / f".{path.name}.{uuid4().hex[:8]}.tmp"
    try:
        with open(temporary, "xb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        try:
            os.link(temporary, path)
        except OSError as exc:
            if exc.errno not in {errno.EPERM, errno.EOPNOTSUPP, errno.ENOTSUP, errno.EXDEV}:
                raise
            _rename_exclusive(temporary, path)
        _fsync_directory(path.parent)
    except BaseException:
        with contextlib.suppress(OSError):
            temporary.unlink(missing_ok=True)
        raise
    else:
        temporary.unlink(missing_ok=True)


def _rename_exclusive(source: Path, destination: Path) -> None:
    """Atomically move a new identity without replacing an existing entry."""
    if os.name == "nt":
        # Windows rename fails when the destination exists.
        os.rename(source, destination)
        return
    native = ctypes.CDLL(None, use_errno=True)
    if sys.platform == "darwin":
        rename = getattr(native, "renamex_np", None)
        if rename is not None:
            rename.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint]
            rename.restype = ctypes.c_int
            result = rename(os.fsencode(source), os.fsencode(destination), 4)  # RENAME_EXCL
        else:
            result = None
    else:
        rename = getattr(native, "renameat2", None)
        if rename is not None:
            rename.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
            rename.restype = ctypes.c_int
            result = rename(-100, os.fsencode(source), -100, os.fsencode(destination), 1)  # AT_FDCWD, RENAME_NOREPLACE
        else:
            result = None
    if result is None:
        raise OSError(errno.ENOTSUP, "exclusive rename is unavailable", destination)
    if result != 0:
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code), destination)


def _temporary_copy(path: Path, owner: str | None) -> Path:
    """The temporary sibling a durable write goes through: named for its owner
    where it has one, so the owner can find it again."""
    return path.parent / f".{path.name}.{owner or uuid4().hex[:8]}.tmp"


#: A file as the failure memo and the note memo know it, from the descriptor
#: it was read through: size, modification time, inode number, version scheme
#: and token. Windows uses the opened handle's ChangeTime, with a content
#: digest fallback where native change metadata is unsupported; Unix uses
#: ctime. Neither Windows creation time nor a fixed-width inode is a version.
_FileKey = tuple[int, int, int, str, int]
_DatabaseSignature = tuple[str, int, int, int, str, int]


def file_key(read: os.stat_result, source: int | str | Path | None = None) -> _FileKey:
    """A file's key as the handle's memos take it: the size, modification time
    and inode number ``read`` holds, and the file's version scheme and token —
    the status-change time ``read`` holds on Unix; on Windows the change time
    of the file ``source`` names, an open descriptor or a path, or the SHA-256
    of its bytes where that is not to be had. On Windows a call without
    ``source`` is refused."""
    scheme, token = file_change_token(read, source)
    return (read.st_size, read.st_mtime_ns, read.st_ino, scheme, token)


def _signature(name: str, read: os.stat_result) -> ObjectSignature:
    """The settle window's signature of an object: its size and modification
    time (sharing.md § Arrival states)."""
    return ObjectSignature(object_hash=name, size=read.st_size, mtime_ns=read.st_mtime_ns)


def open_regular(path: str | os.PathLike[str]) -> BinaryIO:
    """Open the file at ``path`` for reading where it is a regular file, and
    read it no further than the size its descriptor reports.

    Anything else there — a pipe, a device, a directory — raises `OSError`
    without being read, and nothing waits on it: the opening is
    :func:`openphysics.oscompat.regular_files.open_regular_file`, which stats
    the path first, then opens it without blocking and checks its descriptor
    again, since the entry may be replaced between the two. The file returned
    yields at most the size the descriptor reported at the open, and raises
    `OSError` where the file yields fewer bytes or more, as a file still being
    written and a kernel file reporting size 0 do (sharing.md § Arrival states).
    """
    raw, opened = open_regular_file(path)
    return _Sized(raw, opened.st_size, os.fspath(path))  # type: ignore[arg-type, return-value]


class _Sized(io.RawIOBase):
    """A regular file of an origin, read no further than ``size``, the size its
    descriptor reported when it was opened.

    A read up to ``size`` reads the file; one past it reads a single byte to
    tell whether the file ends there. A file that ends before ``size``, or goes
    on past it, is still changing, and the read raises `OSError`.
    """

    def __init__(self, raw: io.FileIO, size: int, path: str) -> None:
        super().__init__()
        self._raw = raw
        self._size = size
        self._offset = 0
        self._path = path

    def readable(self) -> bool:
        return True

    def fileno(self) -> int:
        return self._raw.fileno()

    def readinto(self, buffer: Any) -> int:
        view = memoryview(buffer).cast("B")
        left = self._size - self._offset
        if left <= 0:
            self._at_size()
            return 0
        count = self._raw.readinto(view[: min(len(view), left)])
        if not count:
            raise _changing(self._path)
        self._offset += count
        return count

    def readall(self) -> bytes:
        chunks: list[bytes] = []
        while self._offset < self._size:
            chunk = self._raw.read(self._size - self._offset)
            if not chunk:
                raise _changing(self._path)
            chunks.append(chunk)
            self._offset += len(chunk)
        self._at_size()
        return b"".join(chunks)

    def _at_size(self) -> None:
        """At the reported size, the file ends there, or it is still changing."""
        if self._raw.read(1):
            raise _changing(self._path)

    def close(self) -> None:
        if not self.closed:
            self._raw.close()
        super().close()


def _changing(path: str) -> OSError:
    """A file that yields other than the size its descriptor reports: still
    changing, an availability condition (sharing.md § Arrival states)."""
    return OSError(errno.EAGAIN, "the file yields other than the size it reports", path)


class OriginFileUnreadableError(OriginUnavailableError, OSError):
    """A file of an origin that could not be read, for another reason than its
    absence (sharing.md § origin.py).

    An unavailable origin, so an operation reading a checkpoint refuses with
    it; and an `OSError`, so a reader that answers a file it cannot read as an
    availability condition (§ Arrival states) answers it so.
    """


def unreadable_file(path: str | os.PathLike[str], exc: OSError) -> OriginFileUnreadableError:
    """The file at ``path`` could not be read, for the reason ``exc`` gives: the
    path and the reason the system gave, in the form a wrapping sentence takes
    after its colon."""
    return OriginFileUnreadableError(f"{os.fspath(path)}: {exc.strerror or exc}")


def _hash_file(path: str) -> tuple[str, int, int] | None:
    """The SHA-256 of the regular file at ``path``, hashed as it streams, with
    that file's size and modification time taken before the read; ``None``
    where it cannot be read."""
    try:
        with open_regular(path) as handle:
            read = os.fstat(handle.fileno())
            digest = hashlib.file_digest(handle, "sha256").hexdigest()
    except OSError:
        return None
    return digest, read.st_size, read.st_mtime_ns


def _holds_exactly(path: Path, payload: bytes) -> bool:
    """Whether the file at ``path`` holds exactly ``payload``."""
    try:
        with open_regular(path) as handle:
            if os.fstat(handle.fileno()).st_size != len(payload):
                return False
            return handle.read() == payload
    except OSError:
        return False


def _fsync_directory(directory: Path) -> None:
    """Flush a directory entry, where the platform offers the operation."""
    if os.name == "nt":
        return
    descriptor = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


#: Past this many files made durable at once, one `syncfs` of each file system
#: they sit on flushes them all, where the platform offers the call.
_SYNCFS_FROM = 64

#: The most temporary copies `write_objects` holds before it makes them durable
#: and places them: one object report's worth, since a Push's step 2 reports
#: once per batch placed (sharing.md § Types).
_WRITE_BATCH = OBJECTS_PER_REPORT

#: The file systems whose `syncfs` flushes at least what an fsync of each file
#: would, by the magic number `statfs` reports: xfs, btrfs and tmpfs.
_SYNCFS_FILE_SYSTEMS = frozenset({0x58465342, 0x9123683E, 0x01021994})

#: The number `statfs` reports for ext2, ext3 and ext4 alike; of the three, only
#: an ext4 mount's `syncfs` is taken for the fsyncs.
_EXT_FILE_SYSTEMS = 0xEF53


def make_durable(paths: Iterable[Path]) -> None:
    """Make files durable: an fsync each, or one `syncfs` per file system.

    `syncfs` (Linux) writes back every dirty page and inode of one file system
    and waits for it, so where many files are made durable at once, one call
    per file system stands for an fsync of each, on a file system whose
    `syncfs` is known to flush as much. Elsewhere, and where the call fails,
    each file is fsynced (sharing.md § Write order).
    """
    files = list(dict.fromkeys(Path(path) for path in paths))
    syncfs = _syncfs() if len(files) > _SYNCFS_FROM else None
    if syncfs is None:
        for path in files:
            _fsync_file(path)
        return
    devices: dict[int, tuple[Path, list[Path]]] = {}
    for path in files:
        directory = path.parent
        devices.setdefault(os.stat(directory).st_dev, (directory, []))[1].append(path)
    for directory, members in devices.values():
        if _honours_syncfs(directory) and _synced(syncfs, directory):
            continue
        for path in members:
            _fsync_file(path)


def _honours_syncfs(directory: Path) -> bool:
    """Whether one `syncfs` of the file system holding ``directory`` flushes at
    least what an fsync of each of its files would (sharing.md § Write order)."""
    kind = _file_system_type(directory)
    if kind == _EXT_FILE_SYSTEMS:
        return _mount_type(directory) == "ext4"
    return kind in _SYNCFS_FILE_SYSTEMS


def _mount_type(directory: Path) -> str | None:
    """The file system type `/proc/self/mountinfo` names for the mount holding
    ``directory``, matched by its device."""
    try:
        device = os.stat(directory).st_dev
        lines = Path("/proc/self/mountinfo").read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError):
        return None
    wanted = f"{os.major(device)}:{os.minor(device)}"
    for line in lines:
        fields = line.split()
        if len(fields) > 2 and fields[2] == wanted and "-" in fields[6:]:
            separator = fields.index("-", 6)
            if separator + 1 < len(fields):
                return fields[separator + 1]
    return None


def _synced(syncfs: Callable[[int], int], directory: Path) -> bool:
    """Whether one `syncfs` of the file system holding ``directory`` succeeded."""
    try:
        descriptor = os.open(directory, os.O_RDONLY)
    except OSError:
        return False
    try:
        return syncfs(descriptor) == 0
    finally:
        os.close(descriptor)


def fsync_directories(directories: Iterable[Path]) -> None:
    """Fsync each distinct directory once."""
    for directory in dict.fromkeys(Path(directory) for directory in directories):
        _fsync_directory(directory)


def make_directories(directory: Path) -> tuple[Path, ...]:
    """Create ``directory`` and each missing directory above it.

    Answers the directories that gained an entry, deepest first — the one
    holding each directory created — which the writer makes durable
    (sharing.md § Write order).
    """
    missing: list[Path] = []
    current = directory
    while not current.is_dir():
        missing.append(current)
        if current.parent == current:
            break
        current = current.parent
    for path in reversed(missing):
        try:
            path.mkdir()
        except FileExistsError:
            if not path.is_dir():
                raise
    return tuple(path.parent for path in missing)


def _fsync_file(path: Path) -> None:
    with open(path, "rb+") as handle:
        os.fsync(handle.fileno())


_LINUX_CALLS: dict[str, Any] = {}


def _linux_call(name: str, argtypes: Sequence[Any]) -> Any:
    """The C library's ``name``, on Linux, where the library has it."""
    if name not in _LINUX_CALLS:
        call = None
        if sys.platform.startswith("linux"):
            try:
                call = getattr(ctypes.CDLL(None, use_errno=True), name)
                call.argtypes = list(argtypes)
                call.restype = ctypes.c_int
            except (OSError, AttributeError):
                call = None
        _LINUX_CALLS[name] = call
    return _LINUX_CALLS[name]


def _syncfs() -> Callable[[int], int] | None:
    """The C library's `syncfs`, where the platform has one."""
    return _linux_call("syncfs", [ctypes.c_int])


def _file_system_type(directory: Path) -> int | None:
    """The magic number `statfs` reports for the file system holding ``directory``.

    `struct statfs` opens with the type as a word; a platform laying it out
    otherwise reads as a type no file system has, which fsyncs each file.
    """
    statfs = _linux_call("statfs", [ctypes.c_char_p, ctypes.c_void_p])
    if statfs is None:
        return None
    buffer = ctypes.create_string_buffer(512)
    if statfs(os.fsencode(directory), buffer) != 0:
        return None
    return ctypes.c_long.from_buffer(buffer).value & 0xFFFFFFFF


__all__ = [
    "CHECKPOINTS_DIRNAME",
    "CHECKPOINT_FILE_NAME",
    "DATABASE_FILE_NAME",
    "DATABASE_OBJECTS_SUFFIX",
    "DATABASE_OBSERVATION_SUFFIX",
    "DatabaseObservation",
    "DatabaseRead",
    "NOTES_DIRNAME",
    "NOTE_FORMAT_VERSION",
    "OBJECTS_DIRNAME",
    "ORIGIN_FILE_NAME",
    "OriginFileUnreadableError",
    "OriginStore",
    "checkpoint_id_for",
    "file_key",
    "fsync_directories",
    "is_contained_path",
    "is_origin_id",
    "make_directories",
    "make_durable",
    "manifest_bytes",
    "manifest_from_json",
    "manifest_to_json",
    "note_from_json",
    "note_to_json",
    "open_regular",
    "parse_checkpoint",
    "unreadable_file",
    "write_durably",
]
