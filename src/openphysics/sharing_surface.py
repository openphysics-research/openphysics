"""The sharing surface the daemon routes and the ``share.*`` tools answer from.

Reads over the attached origins and their checkpoints, the structured Diff, the
origin bookkeeping writes, the operations — Pull, Move Base, Push, and the
restore of a fresh workspace — with the Pull and Move Base previews they hold,
the daemon-start recovery, the discovery watcher's pass, and the arrival
notifications the attention inbox lists. The daemon and the MCP server each hold
one :class:`SharingSurface` on their ``BackendService``; the MCP server's
surface calls the sharing library in its own process, which is what keeps it
independent of the daemon, and only reads and diffs there.

The daemon runs one operation of an origin at a time — an apply, a Push preview
or confirmation, a scope selection, a detach, a restore, a note's edit — so a
detach waits behind a Push the daemon is running rather than landing between
two of its steps. A Pull or Move Base preview is built and held beside them, so
it answers while another client's operation of the origin runs.

Each operation reports its progress into a snapshot kept per origin, which the
progress route reads without a lock: the library reports each stage through
the `Progress` an operation's run hands it, and the run's snapshot is replaced
whole at every report.

Every origin is read through ``bookkeeping.open_origin``, the process's one
``OriginStore`` handle per origin. The handle carries the objects it has
verified and the last classification of each checkpoint, so the watcher's
passes, every read and every operation share the settle comparison and the
sticky `complete`. A checkpoint id names its manifest's bytes, so what a
verified manifest says is cached by id for the life of the process.

A checkpoint's note is read beside it in every history read, and edited under
the origin's operation lock like the operations; the watcher sees a note change
by its file's signature, never by reading it.

The daemon routes and MCP tools use the same payload shapes; discovery and the
arrival notifications are handled by this surface too.
"""

from __future__ import annotations

import base64
import json
import os
import sqlite3
import tempfile
import threading
from collections import OrderedDict
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from datetime import datetime
from dataclasses import asdict, dataclass, field, replace
from functools import partial
from pathlib import Path
from stat import S_ISREG
from typing import TYPE_CHECKING, Any

from .common import utc_now
from .errors import (
    CheckpointIncompleteError,
    CheckpointInvalidError,
    CheckpointUnsupportedError,
    DatabaseModifiedError,
    InstallIncompleteError,
    InstallInProgressError,
    NotFoundError,
    OpenPhysicsError,
    OriginUnavailableError,
    ValidationError,
)
from .oscompat import expand_user
from .sharing import bookkeeping, database, history, operations, reconcile
from .sharing.canonical import (
    anchor_from_json,
    anchor_to_json,
    canonical_json,
    file_unit_id,
    is_object_hash,
    is_text,
    parse_file_unit_id,
    require_object_hash,
)
from .sharing.capture import file_object_read, root_members, stable_install_read
from .sharing.diff import (
    WORKSPACE_LABEL,
    comparable_checkpoint,
    comparable_workspace,
    logical_family,
    state_payloads,
    diff_states,
)
from .sharing.discovery import classify_checkpoint, note_signatures, scan_origin
from .sharing.families import (
    FAMILY_REGISTRY,
    SCOPE_KEY_BY_FAMILY,
    SETTINGS_FAMILIES,
    SHAPE_BY_FAMILY,
    NameRead,
    display_name,
    family_for,
    unit_references,
)
from .sharing.families.research_file import path_kind, walk_files
from .sharing.install import recover_install
from .sharing.materialize import counted, materialization_store, materialize, member_reader
from .sharing.origin import (
    OriginFileUnreadableError,
    OriginStore,
    is_origin_id,
    manifest_to_json,
    open_regular,
    parse_checkpoint,
)
from .sharing.publish import (
    prepare_push,
    publish_attempt,
    recover_push,
    staged_database_path,
)
from .sharing.types import (
    NO_PROGRESS,
    Arrival,
    CaptureContext,
    Choice,
    ComparableState,
    DiffResult,
    FileDiff,
    IdentityEvent,
    Materialization,
    Preview,
    Progress,
    ProgressStage,
    ProvenanceEntry,
    PublishAttempt,
    ReconciliationPlan,
    UnitDiff,
    UnitDisposition,
    UnitRef,
)
from .store import OpenPhysicsStore
from .store import _internal as store_internal

if TYPE_CHECKING:  # pragma: no cover - typing only
    from .project import ProjectPaths


#: The attention item id prefix of an arrival notification. The rest of the id
#: is `<origin id>:<checkpoint ids>`, the ids it lists sorted and comma-separated,
#: so an acked id is the record of exactly which checkpoints were dismissed.
ARRIVAL_ITEM_PREFIX = "sharing_arrival:"

#: The most the row's `last_seen_at` lags the watcher's last read of a folder
#: it keeps reading. Each row write is a database write every idle loop reads as
#: activity, so a quiet pass inside this interval writes nothing.
_SEEN_WRITE_SECONDS = 600

#: The largest file whose bytes a unit read carries.
_INSPECT_DATA_LIMIT = 1024 * 1024

#: The Push attempt states whose checkpoint this workspace published.

#: The most Pull and Move Base previews the daemon holds; past it, the least
#: recently prepared, refreshed or
#: resolved goes first.
_PREVIEW_LIMIT = 16

#: The operations an install carries, as a refusal names them.
_OPERATION_NAMES = {"pull": "Pull", "move_base": "Move Base", "restore": "restore"}

#: How many materializations' contents listings without `related` a process
#: keeps: those it listed last.
_CONTENTS_KEPT = 2

#: One row of a contents listing without `related`: its family, identity,
#: shape and display name.
_ContentsRow = tuple[str, str, str, str]

#: A roster write path or its validation, as the install takes them.
RosterCall = Callable[[Sequence[Any]], Any]


class _Run:
    """One running operation's progress: what it last reported.

    The library reports into it from the operation's thread. Each report
    replaces the snapshot whole and never changes it in place, so a poll on
    another thread reads the report before or the one after. ``None`` until
    the first report. `reported` holds each stage the run entered, so an
    apply or a restore can tell the install its own run began, committed or
    finished.
    """

    __slots__ = ("client_request_id", "operation", "reported", "snapshot")

    def __init__(self, operation: str, client_request_id: str | None) -> None:
        self.operation = operation
        self.client_request_id = client_request_id
        self.snapshot: dict[str, Any] | None = None
        self.reported: set[str] = set()

    def stage(
        self,
        name: ProgressStage,
        *,
        done: int | None = None,
        total: int | None = None,
        detail: str | None = None,
    ) -> None:
        snapshot: dict[str, Any] = {
            "active": True,
            "operation": self.operation,
            "stage": name,
        }
        if done is not None:
            snapshot["done"] = done
        if total is not None:
            snapshot["total"] = total
        if detail is not None:
            snapshot["detail"] = detail
        if self.client_request_id is not None:
            snapshot["client_request_id"] = self.client_request_id
        self.reported.add(name)
        self.snapshot = snapshot


class _ProgressBoard:
    """The operations each origin is running, as their progress snapshots.

    An origin's runs are a tuple replaced whole, oldest first, under a lock the
    writers alone take; a read takes none. An origin running two operations at
    once shows the one that started last among those that have reported.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._runs: dict[str, tuple[_Run, ...]] = {}

    @contextmanager
    def running(
        self, origin_ids: Iterable[str], operation: str, client_request_id: str | None
    ) -> Iterator[Progress]:
        """Report an operation under each of ``origin_ids`` while the block runs."""
        run = _Run(operation, client_request_id)
        origins = tuple(dict.fromkeys(origin_ids))
        with self._lock:
            for origin_id in origins:
                self._runs[origin_id] = (*self._runs.get(origin_id, ()), run)
        try:
            yield run
        finally:
            with self._lock:
                for origin_id in origins:
                    remaining = tuple(
                        other for other in self._runs.get(origin_id, ()) if other is not run
                    )
                    if remaining:
                        self._runs[origin_id] = remaining
                    else:
                        self._runs.pop(origin_id, None)

    def snapshot(self, origin_id: str) -> dict[str, Any]:
        """The origin's snapshot, the caller's own copy; read without the lock."""
        for run in reversed(self._runs.get(origin_id, ())):
            snapshot = run.snapshot
            if snapshot is not None:
                return dict(snapshot)
        return {"active": False}


@dataclass(frozen=True)
class DiscoveryReport:
    """What one discovery pass observed: the origins whose checkpoints were
    classified differently from their previous pass, and those whose bound
    folder started or stopped holding them; and ``local_failures``, an
    ``(origin id, detail)`` pair for each origin whose checkpoints, as the
    pass recorded them, hold one that met a local failure, the detail that of
    the first in the scan's order."""

    checkpoints_changed: tuple[str, ...] = ()
    availability_changed: tuple[str, ...] = ()
    local_failures: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class _Header:
    """What a listing row reads from a verified manifest."""

    collaborator_name: str | None = None
    created_at: str | None = None
    created_with: tuple[str, str | None] | None = None
    edges: tuple[ProvenanceEntry, ...] | None = None
    scope: tuple[str, ...] | None = None


@dataclass
class _OriginWatch:
    """The watcher's record of one origin between passes.

    `available` is `None` until the first pass observes the origin. `states` is
    the classification the watcher last reported, by checkpoint id, `warned`
    the checkpoints it reported with their `database_modified` warning, and
    `notes` the note files' signatures it last recorded. `seen_at` is when a
    pass last read the folder, and `written_seen_at` the read this process last
    wrote to the row.
    """

    available: bool | None = None
    states: dict[str, str] = field(default_factory=dict)
    warned: dict[str, tuple[Any, ...] | None] = field(default_factory=dict)
    notes: dict[str, tuple[int, int]] = field(default_factory=dict)
    seen_at: str | None = None
    written_seen_at: str | None = None


class SharingSurface:
    """One process's sharing reads, bookkeeping writes and discovery watcher."""

    def __init__(self, store: OpenPhysicsStore, paths: ProjectPaths) -> None:
        self._store = store
        self._paths = paths
        self._lock = threading.Lock()
        self._pass_lock = threading.Lock()
        # One build at a time in this process, so a second read of a checkpoint
        # being built reuses that build rather than making another.
        self._materialize_lock = threading.Lock()
        self._headers: dict[tuple[str, str], tuple[tuple[Any, ...], _Header]] = {}
        self._watch: dict[str, _OriginWatch] = {}
        self._previews: OrderedDict[str, Preview] = OrderedDict()
        # The contents listings without `related` of the materializations
        # listed last, by origin, checkpoint and source key, under a lock of
        # their own taken for a lookup and for a store, never across a build.
        self._contents_lock = threading.Lock()
        self._contents: OrderedDict[
            tuple[str, str, tuple[Any, ...]], tuple[_ContentsRow, ...]
        ] = OrderedDict()
        self._operation_locks: dict[str, threading.Lock] = {}
        self._board = _ProgressBoard()
        # A committed install this process left unfinished, a step a retry can
        # fix having failed, which the watcher retries; and whether the start
        # left the Pushes' recovery for the retry that finishes it.
        self._unfinished: dict[str, str] | None = None
        self._pushes_deferred = False
        # Open unless a start left its Pushes behind an unfinished install:
        # then no operation takes its turn until the retry has recovered them.
        self._turns = threading.Event()
        self._turns.set()

    # --- progress -------------------------------------------------------------

    def progress(self, origin_id: str) -> dict[str, Any]:
        """The operation of the origin this process is running, as it last
        reported it: ``{"active": False}`` between operations. Takes no lock, so
        a poll never waits behind the operation it reports."""
        return self._board.snapshot(origin_id)

    # --- reads --------------------------------------------------------------

    def origins(self) -> list[dict[str, Any]]:
        """The attached origins, by label then id."""
        return [self._origin_view(row) for row in self._store.list_sharing_origins()]

    def checkpoints(self, origin_id: str) -> dict[str, Any]:
        """Every checkpoint file the origin holds, classified."""
        handle = self._available_handle(origin_id)
        published = self._store.locally_published_checkpoints(origin_id)
        rows = [
            self._checkpoint_row(handle, arrival, published)
            for arrival in scan_origin(handle).values()
        ]
        rows.sort(
            key=lambda row: (
                row["created_at"] is None,
                row["created_at"] or "",
                row["checkpoint_id"],
            )
        )
        return {"origin_id": origin_id, "checkpoints": rows}

    def checkpoint(self, origin_id: str, checkpoint_id: str) -> dict[str, Any]:
        """One checkpoint's listing row and its manifest."""
        handle = self._available_handle(origin_id)
        name = require_object_hash(checkpoint_id, what="checkpoint id")
        arrival = classify_checkpoint(handle, name)
        manifest: dict[str, Any] | None
        try:
            manifest = manifest_to_json(handle.read_checkpoint(name).manifest)
        except (CheckpointInvalidError, CheckpointUnsupportedError, NotFoundError, OSError):
            manifest = None
        return {
            "origin_id": origin_id,
            **self._checkpoint_row(handle, arrival, self._store.locally_published_checkpoints(origin_id)),
            "manifest": manifest,
        }

    def contents(
        self, origin_id: str, checkpoint_id: str, *, related: bool = True
    ) -> dict[str, Any]:
        """An index of a checkpoint's research and evidence: each unit by its
        family, identity, shape and display name, with `related`, the units its
        unit read lists as its references, as `{family, id}` pairs, each pair
        once in the order it is first named; empty for a file and a directory.

        Without ``related`` the rows carry the other four keys, in the same
        order, and no unit's references are read: the listing `share.list_contents`
        pages through. Such a listing is kept for the two materializations this
        process listed last, by the origin, the checkpoint and the
        materialization's source key, at which a finished materialization never
        changes, so a later page reads a slice of it. Every call still
        classifies the checkpoint and takes its materialization, which refuse
        an origin that went or a checkpoint that no longer reads as they would
        for a first call, and reads the database warning from the
        materialization it took. A kept index can still be read when a share
        import's `import.json` object has gone. A fresh index needs that object."""
        handle = self._available_handle(origin_id)
        name = require_object_hash(checkpoint_id, what="checkpoint id")
        state, materialization = self._checkpoint_side(handle, name)
        answer = {"origin_id": origin_id, "checkpoint_id": checkpoint_id}
        if related:
            return {
                **answer,
                "units": _contents_rows(state, related=True),
                **_modified_view([materialization]),
            }
        key = (
            origin_id, materialization.checkpoint.checkpoint_id, materialization.source_key,
        )
        with self._contents_lock:
            kept = self._contents.get(key)
            if kept is not None:
                self._contents.move_to_end(key)
        if kept is None:
            kept = tuple(
                (row["family"], row["id"], row["shape"], row["name"])
                for row in _contents_rows(state, related=False)
            )
            with self._contents_lock:
                self._contents[key] = kept
                self._contents.move_to_end(key)
                while len(self._contents) > _CONTENTS_KEPT:
                    self._contents.popitem(last=False)
        return {
            **answer,
            "units": [
                {"family": family, "id": unit_id, "shape": shape, "name": name}
                for family, unit_id, shape, name in kept
            ],
            **_modified_view([materialization]),
        }

    def workspace_unit(
        self, *, family: str, unit_id: str, member: str | None = None,
    ) -> dict[str, Any]:
        """Read a unit from the current workspace: a record as its family
        serializes it, with the units its references name; a file's bytes up
        to the inspection limit with its object hash; a directory's fields and
        members, or with `member` the named member of a directory. The answer
        holds a checkpoint's unit read's keys other than `origin_id` and
        `checkpoint_id`, and a caller tells it from a checkpoint's unit read by
        those two being absent.

        A paper and a paper's note file are read from the family the
        workspace holds them in, whichever of their two families was asked:
        the family named first, and where it holds no such unit the other of
        its pair, both in the one read transaction; `family` in the answer
        names the family that holds the unit. Where neither holds it, the
        refusal names the family asked.

        A file's or a directory's read spans rows and files, so it is fenced
        as a Diff of the workspace is (`capture.stable_install_read`): the
        first sample in the read transaction's own snapshot, the second once
        the file or the directory is read. A read that a sharing install or a
        change of a draft crossed raises `CaptureUnstableError`."""
        family_for(family)  # A family no serializer declares is refused here.
        shape = SHAPE_BY_FAMILY[family]
        pair = _paired_family(family, unit_id)
        holder = family
        context = CaptureContext(store=self._store, paths=self._paths, scope=bookkeeping.SCOPE_KEYS)
        with self._store.read_transaction() as connection:
            reading = replace(context, connection=connection)
            if member is not None:
                if shape != "directory":
                    raise ValidationError("Only a directory unit has members.")
                with stable_install_read(self._store, connection=connection):
                    content = _workspace_directory(reading, family, unit_id, member=member)
            elif shape == "file":
                with stable_install_read(self._store, connection=connection):
                    anchor, path = parse_file_unit_id(unit_id)
                    found = _workspace_file_of(reading, family, pair, anchor, path)
                    content = None
                    if found is not None:
                        holder, located = found
                        content = {
                            "anchor": anchor_to_json(anchor), "path": path, **_path_content(located),
                        }
            elif shape == "directory":
                with stable_install_read(self._store, connection=connection):
                    content = _workspace_directory(reading, family, unit_id)
            else:
                content = None
                for held in (family, pair):
                    if held is None:
                        continue
                    reader = family_for(held)
                    if unit_id in reader.unit_ids(reading):
                        holder, content = held, dict(reader.serialize(reading, unit_id))
                        break
            references = (
                [] if content is None or shape != "unit"
                else _references_json(holder, content, _context_read(reading))
            )
        if content is None:
            raise NotFoundError(f"The workspace has no {family} unit {unit_id!r}.")
        return {"family": holder, "id": unit_id, "shape": shape, "content": content,
                "references": references,
                "database_modified": False, "database_warning": None}

    def push_attempts(self, origin_id: str) -> list[dict[str, Any]]:
        """Confirmed, unfinished publications survive a panel or extension restart."""
        self._origin_row(origin_id)
        return [self._attempt_view(str(row["attempt_id"])) for row in
                self._store.list_sharing_publish_attempts(
                    origin_id=origin_id, states=["prepared", "objects_written", "published"])]

    def unit(
        self, origin_id: str, checkpoint_id: str, *, family: str, unit_id: str,
        member: str | None = None,
    ) -> dict[str, Any]:
        """One unit of a complete checkpoint, read from its materialization; a
        record with the units its references name there.

        A paper asked for under either literature family, and a paper's note
        file under either note-file family, are read from the family that
        holds them in the checkpoint: the family named first, and where it
        holds no such unit the other of its pair, both in the one local read;
        `family` in the answer names the family that holds the unit. The
        restricted member of a pair is asked only where the checkpoint's
        scope carries its key. Where neither holds the unit, the refusal is
        the family asked's: the scope's where its key is missing from the
        scope, its shape's otherwise.

        A file or a directory member whose object the origin no longer holds
        is refused as still arriving, and so is a read of the materialization
        that fails for a reason of this machine's."""
        handle = self._available_handle(origin_id)
        name = require_object_hash(checkpoint_id, what="checkpoint id")
        family_for(family)  # A family no serializer declares is refused here.
        shape = SHAPE_BY_FAMILY[family]
        pair = None if member is not None else _paired_family(family, unit_id)
        with self._materialize_lock:
            materialization = materialize(handle, name, self._paths)
        manifest = materialization.checkpoint.manifest
        carried = _scope_carries(family, manifest.scope)
        if pair is not None and not _scope_carries(pair, manifest.scope):
            pair = None
        unscoped = f"The checkpoint carries no {family} unit {unit_id!r}."
        if not carried and pair is None:
            raise NotFoundError(unscoped)
        holder = family
        with database.local_read(Path(materialization.root)):
            store = materialization_store(Path(materialization.root))
            context = CaptureContext(
                store=store,
                paths=store.paths,
                scope=tuple(manifest.scope),
                origin_id=manifest.origin,
            )
            if member is not None:
                if shape != "directory":
                    raise ValidationError("Only a directory unit has members.")
                payload = _directory_payload(handle, context, family, unit_id)
                digest = dict(payload["entries"]).get(member)
                if digest is None:
                    raise NotFoundError(f"The directory {unit_id!r} has no member {member!r}.")
                content = {"path": member, **_object_content(handle, digest)}
            elif shape == "directory":
                content = _directory_content(handle, context, family, unit_id)
            else:
                found = _checkpoint_content(handle, context, family, unit_id) if carried else None
                if found is None and pair is not None:
                    found = _checkpoint_content(handle, context, pair, unit_id)
                    holder = pair
                if found is None:
                    raise NotFoundError(
                        unscoped if not carried
                        else f"The checkpoint carries no {family} {shape} {unit_id!r}."
                    )
                content = found
            references = (
                _references_json(holder, content, _context_read(context, directories=False))
                if shape == "unit" and member is None else []
            )
        return {
            "origin_id": origin_id,
            "checkpoint_id": name,
            "family": holder,
            "id": unit_id,
            "shape": shape,
            "content": content,
            "references": references,
            **_modified_view([materialization]),
        }

    def draft(self, origin_id: str) -> dict[str, Any]:
        """The origin's draft: its base, its selected scope, its pending sources."""
        return self._draft_view(self._origin_row(origin_id))

    def diff(
        self, left: str, right: str, *, client_request_id: str | None = None
    ) -> dict[str, Any]:
        """A structured Diff of two selections, each the workspace or a checkpoint.

        Reported under the origin of each checkpoint side.
        """
        read = [selection for selection in (left, right) if selection != WORKSPACE_LABEL]
        origins = [
            origin_id
            for origin_id, separator, _ in (str(selection).partition(":") for selection in read)
            if separator and is_origin_id(origin_id)
        ]
        with self._board.running(origins, "diff", client_request_id) as progress:
            sides: list[ComparableState] = []
            materializations: list[Materialization] = []
            for selection in (left, right):
                if selection == WORKSPACE_LABEL:
                    sides.append(self._diff_side(selection)[0])
                    continue
                side, materialization = self._diff_side(
                    selection, counted(progress, len(materializations), len(read))
                )
                sides.append(side)
                if materialization is not None:
                    materializations.append(materialization)
            return {
                **_diff_view(diff_states(*sides, progress=progress)),
                **_modified_view(materializations),
            }

    # --- origin bookkeeping -------------------------------------------------

    def create_origin(
        self,
        *,
        folder: str,
        label: str,
        audience: str,
    ) -> dict[str, Any]:
        """Create an origin in ``folder`` and attach it."""
        root = _folder_path(folder)
        if not is_text(label):
            raise ValidationError("An origin's label must be text that encodes as UTF-8.")
        try:
            origin = OriginStore.create(
                root,
                label=label,
                audience=audience,  # type: ignore[arg-type]
            )
        except OSError as exc:
            raise ValidationError(f"Cannot create an origin in {root}: {exc}") from exc
        return self._attach(origin, root)

    def attach_origin(self, *, folder: str) -> dict[str, Any]:
        """Attach the origin ``folder`` holds, or bind it to one already attached."""
        root = _folder_path(folder)
        return self._attach(OriginStore(root), root)

    def rebind_origin(self, origin_id: str, *, folder: str) -> dict[str, Any]:
        self._origin_row(origin_id)
        root = _folder_path(folder)
        return self._attach(OriginStore(root), root, expected=origin_id)

    def detach_origin(self, origin_id: str) -> dict[str, Any]:
        """Detach an origin, reporting any published checkpoint left unrecorded.

        Waits behind an operation of the origin this process is running, a Push
        among them, so the detach never lands between two of its steps.
        """
        with self._operating(origin_id):
            dropped = bookkeeping.detach_origin(self._store, origin_id)
            with self._lock:
                self._watch.pop(origin_id, None)
                for preview_id in [
                    held.preview_id
                    for held in self._previews.values()
                    if held.origin_id == origin_id
                ]:
                    del self._previews[preview_id]
        return {
            "origin_id": origin_id,
            "detached": True,
            "warnings": [
                {
                    "checkpoint_id": checkpoint_id,
                    # User-facing detach warning.
                    "message": (
                        f"Checkpoint {checkpoint_id[:12]} was pushed to this "
                        "origin and stays in it; this workspace no longer records "
                        "having pushed it."
                    ),
                }
                for checkpoint_id in dropped
            ],
        }

    def select_scope(self, origin_id: str, scope: Sequence[str]) -> dict[str, Any]:
        """Select the scope keys the origin's next Push carries."""
        with self._operating(origin_id):
            bookkeeping.select_scope(self._store, origin_id, scope)  # type: ignore[arg-type]
            return {"draft": self.draft(origin_id)}

    def set_note(
        self,
        origin_id: str,
        checkpoint_id: str,
        *,
        collaborator_name: str,
        label: str | None = None,
        message: str | None = None,
    ) -> dict[str, Any]:
        """Edit a checkpoint's note: each field given, by ``collaborator_name``,
        now. One small write under the origin's operation lock; no progress."""
        with self._operating(origin_id):
            handle = self._available_handle(origin_id)
            note = handle.set_note(
                checkpoint_id,
                collaborator_name=collaborator_name,
                label=label,
                message=message,
            )
        return {
            "origin_id": origin_id,
            "checkpoint_id": require_object_hash(checkpoint_id, what="checkpoint id"),
            "note": asdict(note),
        }

    # --- operations -------------------------------------------------------------

    def pull_preview(
        self,
        origin_id: str,
        *,
        checkpoint: str,
        revisit: bool = False,
        policy: str = "higher",
        prefer_source: str | None = None,
        client_request_id: str | None = None,
    ) -> dict[str, Any]:
        """Prepare a Pull and hold its preview; an ordinary repeat is a no-op."""
        name = require_object_hash(checkpoint, what="checkpoint id")
        with self._board.running((origin_id,), "pull_preview", client_request_id) as progress:
            preview = operations.preview_pull(
                self._store,
                self._paths,
                origin_id,
                name,
                revisit=revisit,
                policy=policy,  # type: ignore[arg-type]
                prefer_source=prefer_source,
                progress=progress,
            )
            if preview.noop:
                return {"noop": True}
            self._hold_prepared(preview)
            return _preview_view(preview)

    def move_base_preview(
        self,
        origin_id: str,
        *,
        checkpoint: str,
        policy: str = "higher",
        prefer_source: str | None = None,
        client_request_id: str | None = None,
    ) -> dict[str, Any]:
        """Prepare a Move Base onto a checkpoint and hold its preview."""
        name = require_object_hash(checkpoint, what="checkpoint id")
        with self._board.running(
            (origin_id,), "move_base_preview", client_request_id
        ) as progress:
            preview = operations.preview_move_base(
                self._store,
                self._paths,
                origin_id,
                name,
                policy=policy,  # type: ignore[arg-type]
                prefer_source=prefer_source,
                progress=progress,
            )
            self._hold_prepared(preview)
            return _preview_view(preview)

    def preview_choice(
        self, origin_id: str, operation: str, *, preview_id: str,
        choice_id: str | None = None, unit: UnitRef | None = None, published: bool = False,
    ) -> dict[str, Any]:
        """The payloads behind a choice or a name in a held preview. A file side
        also carries the bytes of the object the preview holds, up to the
        inspection limit: a checkpoint side's from the origin, the workspace's
        from its file where that still holds them."""
        preview = self._held(preview_id, origin_id=origin_id, operation=operation)
        plan: ReconciliationPlan = preview.plan  # type: ignore[assignment]
        names = reconcile.plan_names(plan)
        if unit is not None:
            if family_for(unit.family).shape == "file":
                parse_file_unit_id(unit.unit_id)
            rows = names.inspect(unit, published=published)
        else:
            assert choice_id is not None
            rows = reconcile.inspect_choice(plan, choice_id)
        sides = []
        for row in rows:
            read_name = partial(names.published_payload, row["side"]) if published else names.payload
            sides.append({
                **row,
                "references": _references_json(row["family"], row["content"], read_name)
                if row["shape"] == "unit" and row["content"] else [],
            })
        if any(row["shape"] == "directory" and row["content"] for row in sides):
            handle = self._open(origin_id)
            for row in sides:
                if row["shape"] == "directory" and row["content"]:
                    row["content"] = _held_directory_content(handle, row, names.workspace_member_size)
        if any(row["shape"] == "file" and row["content"] for row in sides):
            handle = self._open(origin_id)
            context = CaptureContext(
                store=self._store, paths=self._paths, scope=bookkeeping.SCOPE_KEYS
            )
            with self._store.read_transaction() as connection:
                reading = replace(context, connection=connection)
                for row in sides:
                    if row["shape"] == "file" and row["content"]:
                        row["content"] = {
                            **row["content"],
                            **_held_file_content(reading, handle, row),
                        }
        return {"preview_id": preview_id, "checkpoint_id": preview.checkpoint_id, "sides": sides}

    def resolve(
        self,
        origin_id: str,
        operation: str,
        *,
        preview_id: str,
        choices: Mapping[str, str],
        client_request_id: str | None = None,
    ) -> dict[str, Any]:
        """Replace a held preview with the plan under current answers, without installing."""
        with self._operating(origin_id):
            preview = self._held(preview_id, origin_id=origin_id, operation=operation)
            with self._board.running(
                (origin_id,), f"{operation}_preview", client_request_id
            ) as progress:
                resolved = operations.resolve_preview(
                    self._store, self._paths, preview, choices, progress=progress
                )
            self._release(preview_id)
            if resolved.noop:
                return {"noop": True}
            self._hold(resolved)
            return _preview_view(resolved)

    def discard(self, origin_id: str, operation: str, *, preview_id: str) -> dict[str, Any]:
        """Drop a held preview its client set aside; `discarded` says whether it
        was held. One held as another origin's or operation's is refused. The
        discard takes no operation turn: a resolve or an apply running on the
        preview already holds what it reads."""
        with self._lock:
            preview = self._previews.get(preview_id)
            if preview is not None:
                _refuse_another_operation(preview, origin_id=origin_id, operation=operation)
                del self._previews[preview_id]
        return {"origin_id": origin_id, "preview_id": preview_id, "discarded": preview is not None}

    def apply(
        self,
        origin_id: str,
        operation: str,
        *,
        preview_id: str,
        choices: Mapping[str, str],
        set_roster: RosterCall,
        validate_roster: RosterCall,
        load_modified: bool = False,
        client_request_id: str | None = None,
    ) -> dict[str, Any]:
        """Install a held preview, or answer the preview to apply next.

        That is its refresh where its inputs moved, or the preview resolved
        under the answers where they leave a choice unresolved, showing the
        choices they raised. Either is held under its own fresh id and the
        refused one is dropped, so a retry of the same request is refused rather
        than installing answers given before the inputs moved. A Pull whose refresh finds its checkpoint
        already covered answers the no-op. A committed install that could not
        make some placements has still installed: it answers as applied, the
        placements it missed as warnings. A preview of a checkpoint whose
        database does not hash to its manifest's value installs only with
        ``load_modified``: without it the apply answers the warning, marked
        `database_modified`, and the preview stays held for the request that
        carries the user's answer.
        """
        with self._operating(origin_id):
            preview = self._held(preview_id, origin_id=origin_id, operation=operation)
            run: _Run | None = None
            try:
                with self._board.running(
                    (origin_id,), operation, client_request_id
                ) as progress:
                    run = progress  # type: ignore[assignment]
                    refreshed = operations.apply_preview(
                        self._store,
                        self._paths,
                        preview,
                        choices,
                        load_modified=load_modified,
                        set_roster=set_roster,
                        validate_roster=validate_roster,
                        progress=progress,
                    )
            except DatabaseModifiedError as question:
                return _asking(question)
            except InstallIncompleteError as incomplete:
                self._release(preview_id)
                return self._applied(preview, warnings=[str(incomplete)])
            except Exception as failure:
                refusal = self._failed_install(
                    failure,
                    operation=preview.operation,
                    origin_id=origin_id,
                    checkpoint_id=preview.checkpoint_id,
                    reported=set() if run is None else run.reported,
                )
                if refusal is None:
                    raise
                message, committed = refusal
                if committed:
                    self._release(preview_id)
                return {"ok": False, "errors": [{"message": message}]}
            if refreshed is not None:
                self._release(preview_id)
                if refreshed.noop:
                    return {"noop": True}
                self._hold(refreshed)
                return {
                    "ok": False,
                    "errors": [{"message": refreshed.notice or operations.MOVED_NOTICE}],
                    "preview": _preview_view(refreshed),
                }
            self._release(preview_id)
            return self._applied(preview, warnings=[])

    def push_preview(
        self,
        origin_id: str,
        *,
        collaborator_name: str,
        scope: Sequence[str] | None = None,
        label: str | None = None,
        message: str | None = None,
        client_request_id: str | None = None,
    ) -> dict[str, Any]:
        """Select the scope where one is given, then prepare the Push, `previewed`,
        with the label and message its checkpoint's note will carry, and count
        what the database it built holds."""
        with self._operating(origin_id):
            handle = self._available_handle(origin_id)
            if scope is not None:
                bookkeeping.select_scope(self._store, origin_id, scope)  # type: ignore[arg-type]
            draft = bookkeeping.read_draft(self._store, origin_id)
            with self._board.running(
                (origin_id,), "push_preview", client_request_id
            ) as progress:
                attempt = prepare_push(
                    self._store,
                    self._paths,
                    handle,
                    collaborator_name=collaborator_name,
                    scope=draft.scope,
                    label=label,
                    message=message,
                    progress=progress,
                )
                counts = _published_counts(self._paths, attempt)
        return {
            "attempt_id": attempt.attempt_id,
            "origin_id": origin_id,
            "checkpoint_id": attempt.checkpoint_id,
            "state": attempt.state,
            "scope": list(attempt.manifest.scope),
            "manifest": manifest_to_json(attempt.manifest),
            "counts": counts,
        }

    def push(
        self, origin_id: str, *, attempt_id: str, client_request_id: str | None = None
    ) -> dict[str, Any]:
        """Confirm a Push attempt and publish it, or retry one left unverified.

        The answer reports the publication into the local origin folder; no
        folder origin reports delivery beyond it. A refusal carries the attempt,
        abandoned or kept for a retry. A failure of this machine's own — an
        `OSError` or a `sqlite3.OperationalError` — answers the same shape, the
        attempt in the state it reached with the failure in its `detail`.
        """
        with self._operating(origin_id):
            row = (
                self._store.get_sharing_publish_attempt(attempt_id)
                if is_text(attempt_id)
                else None
            )
            if row is None or str(row["origin_id"]) != origin_id:
                raise NotFoundError(
                    f"Origin {origin_id} has no Push attempt {attempt_id!r}; preview "
                    "the Push again."
                )
            handle = bookkeeping.open_origin(self._store, origin_id)
            try:
                with self._board.running((origin_id,), "push", client_request_id) as progress:
                    checkpoint = publish_attempt(
                        self._store, self._paths, handle, attempt_id, progress=progress
                    )
            except OpenPhysicsError as refusal:
                return {
                    "ok": False,
                    "errors": [{"message": str(refusal)}],
                    "attempt": self._attempt_view(attempt_id),
                }
            except (OSError, sqlite3.OperationalError) as failure:
                return self._failed_push(attempt_id, failure)
            attempt = self._attempt_view(attempt_id)
            return {
                "attempt_id": attempt_id,
                "origin_id": origin_id,
                "checkpoint_id": checkpoint.checkpoint_id,
                "state": attempt["state"],
                "folder": str(handle.root),
                "transport": None,
                "draft": self.draft(origin_id),
            }

    def restore_workspace(
        self,
        *,
        folder: str,
        checkpoint: str,
        set_roster: RosterCall,
        validate_roster: RosterCall,
        load_modified: bool = False,
        client_request_id: str | None = None,
    ) -> dict[str, Any]:
        """Restore this fresh workspace from a checkpoint of the origin ``folder`` holds.

        Reported under that origin. A checkpoint whose database does not hash
        to its manifest's value is restored only with ``load_modified``; without
        it the restore answers the warning, marked `database_modified`.
        """
        root = _folder_path(folder)
        name = require_object_hash(checkpoint, what="checkpoint id")
        origin_id = OriginStore(root).identity().origin_id
        warnings: list[str] = []
        with self._operating(origin_id, attached=False):
            run: _Run | None = None
            try:
                with self._board.running(
                    (origin_id,), "restore", client_request_id
                ) as progress:
                    run = progress  # type: ignore[assignment]
                    drafts = operations.restore_workspace(
                        self._store,
                        self._paths,
                        root,
                        name,
                        load_modified=load_modified,
                        set_roster=set_roster,
                        validate_roster=validate_roster,
                        progress=progress,
                    )
                restored = [draft.origin_id for draft in drafts[1:]]
            except DatabaseModifiedError as question:
                return _asking(question)
            except InstallIncompleteError as incomplete:
                # Committed: the restore refused every other attached origin, so
                # each one attached now is a draft it recreated.
                warnings.append(str(incomplete))
                restored = [
                    str(other["origin_id"])
                    for other in self._store.list_sharing_origins()
                    if str(other["origin_id"]) != origin_id
                ]
            except Exception as failure:
                refusal = self._failed_install(
                    failure,
                    operation="restore",
                    origin_id=origin_id,
                    checkpoint_id=name,
                    reported=set() if run is None else run.reported,
                )
                if refusal is None:
                    raise
                return {"ok": False, "errors": [{"message": refusal[0]}]}
            row = self._origin_row(origin_id)
            return {
                "origin": self._origin_view(row),
                "draft": self._draft_view(row),
                "restored": [self._draft_view(self._origin_row(other)) for other in restored],
                "warnings": [{"message": message} for message in warnings],
            }

    def recover(self, *, set_roster: RosterCall) -> dict[str, Any]:
        """The daemon's start: an interrupted install, then interrupted Pushes.

        The install goes first, since every other store connection waits on a
        marker it left in `committing` or `finishing`; then each origin with a
        folder bound has its Push attempts recovered. A committed install that
        could not make some placements, and an origin whose folder does not
        answer, are reported rather than raised. Each is
        reported under the origin it resumes.
        """
        report: dict[str, Any] = {
            "install": None,
            "unfinished": None,
            "push": {},
            "unavailable": {},
        }
        marker = self._store.get_sharing_install_state()
        resumed = () if marker is None else (str(marker["origin_id"]),)
        try:
            with self._board.running(resumed, "recovery", None) as progress:
                recover_install(
                    self._store, self._paths, set_roster=set_roster, progress=progress
                )
        except InstallIncompleteError as incomplete:
            report["install"] = str(incomplete)
        except Exception as failure:
            left = self._store.get_sharing_install_state()
            if left is None or left["phase"] != "finishing":
                raise
            # A step a retry can finish failed: the install stays unfinished and
            # holds every store connection, so the Pushes wait for the watcher's
            # retry that finishes it.
            report["unfinished"] = self._keep_unfinished(left, failure)
            with self._lock:
                self._pushes_deferred = True
            self._turns.clear()
            return report
        self._recover_pushes(report)
        return report

    def retry_unfinished_install(self, *, set_roster: RosterCall) -> dict[str, Any] | None:
        """Retry the finish of a committed install this process left unfinished,
        then the recovery of the Pushes a held start left.

        The watcher calls it before each pass. `None`
        where there is neither to do. A retry whose finish cleared the marker
        has finished the install, whatever raised after it: the answer's
        `install` names it, `refused` a placement it refused and `cleanup` what
        raised after the finish. A finish that fails again leaves the marker
        naming the install, keeps it unfinished and is raised.

        Once no marker names the install, the Pushes a held start left are
        recovered, each origin's failure kept in `unavailable` as a start keeps
        it, and the turns reopen. A recovery that cannot read the origins is
        answered in `push_failure` and leaves the Pushes, and the turns closed,
        for the next pass.
        """
        with self._lock:
            unfinished = self._unfinished
            deferred = self._pushes_deferred
        if unfinished is None and not deferred:
            return None
        report: dict[str, Any] = {
            "install": None,
            "refused": None,
            "cleanup": None,
            "pushes_recovered": False,
            "push_failure": None,
            "push": {},
            "unavailable": {},
        }
        if unfinished is not None:
            marker = self._store.get_sharing_install_state()
            if (
                marker is not None
                and marker["phase"] == "finishing"
                and str(marker["checkpoint_id"]) == unfinished["checkpoint_id"]
            ):
                try:
                    with self._board.running(
                        (unfinished["origin_id"],), "recovery", None
                    ) as progress:
                        recover_install(
                            self._store, self._paths, set_roster=set_roster, progress=progress
                        )
                except InstallIncompleteError as incomplete:
                    report["refused"] = str(incomplete)
                except Exception as failure:
                    left = self._store.get_sharing_install_state()
                    if left is not None and left["phase"] == "finishing":
                        self._keep_unfinished(left, failure)
                        raise
                    report["cleanup"] = str(failure)
                report["install"] = {
                    key: unfinished[key] for key in ("operation", "origin_id", "checkpoint_id")
                }
            with self._lock:
                self._unfinished = None
        if deferred:
            try:
                self._recover_pushes(report)
            except Exception as failure:
                report["push_failure"] = str(failure)
                return report
            with self._lock:
                self._pushes_deferred = False
            report["pushes_recovered"] = True
            self._turns.set()
        elif report["install"] is None:
            return None
        return report

    def _keep_unfinished(
        self, marker: Mapping[str, Any], failure: BaseException
    ) -> dict[str, str]:
        """Record the install the marker names as unfinished, for the retry."""
        unfinished = {
            "operation": str(marker["operation"]),
            "origin_id": str(marker["origin_id"]),
            "checkpoint_id": str(marker["checkpoint_id"]),
            "reason": str(failure),
        }
        with self._lock:
            self._unfinished = unfinished
        return dict(unfinished)

    def _recover_pushes(self, report: dict[str, Any]) -> None:
        """Each origin with a folder bound has its Push attempts recovered; an
        origin whose recovery fails keeps its attempts for a later retry, its
        reason in `unavailable`. Raises only where the origins cannot be read."""
        for row in self._store.list_sharing_origins():
            if not row.get("folder_path"):
                continue
            origin_id = str(row["origin_id"])
            try:
                with self._board.running((origin_id,), "recovery", None) as progress:
                    acted = recover_push(
                        self._store,
                        self._paths,
                        bookkeeping.open_origin(self._store, origin_id),
                        progress=progress,
                    )
            except Exception as exc:
                report["unavailable"][origin_id] = str(exc)
                continue
            if acted:
                report["push"][origin_id] = [
                    {"attempt_id": attempt.attempt_id, "state": attempt.state}
                    for attempt in acted
                ]

    def _operating(self, origin_id: str, *, attached: bool = True) -> threading.Lock:
        """The origin's operation lock, held for the length of one operation.

        One is kept per origin this process has run an operation of, so an
        origin not attached is refused before one is made for it, except by the
        restore that attaches it (``attached=False``). A detach keeps the lock:
        a caller already waiting on it holds the origin's next turn. From a
        start that left its Pushes behind an unfinished install until the
        retry has recovered them, no operation takes its turn: each waits as a
        store connection waits on the marker, and is refused the same way.
        """
        if not self._turns.wait(store_internal._INSTALL_WAIT_SECONDS):
            raise InstallInProgressError(
                "The engine is still finishing a sharing install left unfinished at "
                "its last stop, and recovering the Pushes left with it; sharing "
                "operations wait until it has. Try again shortly."
            )
        if attached:
            self._origin_row(origin_id)
        with self._lock:
            return self._operation_locks.setdefault(origin_id, threading.Lock())

    def _hold_prepared(self, preview: Preview) -> None:
        """Hold a new preview, unless its origin was detached while it was built.

        The origin's row is read and the preview held in one section of the
        surface's lock, under which a detach drops the origin's previews once
        its row is gone: a detach that deleted the row first is refused here,
        and one that deletes it after finds the preview held and drops it. The
        preview waits on no operation of its origin.
        """
        with self._lock:
            self._origin_row(preview.origin_id)
            self._keep(preview)

    def _hold(self, preview: Preview) -> None:
        with self._lock:
            self._keep(preview)

    def _keep(self, preview: Preview) -> None:
        """Hold a preview as the most recent; the caller holds the lock."""
        self._previews[preview.preview_id] = preview
        self._previews.move_to_end(preview.preview_id)
        while len(self._previews) > _PREVIEW_LIMIT:
            self._previews.popitem(last=False)

    def _held(self, preview_id: str, *, origin_id: str, operation: str) -> Preview:
        with self._lock:
            preview = self._previews.get(preview_id)
        if preview is None:
            raise ValidationError(
                f"Unknown preview id {preview_id!r}. Prepare the preview again."
            )
        _refuse_another_operation(preview, origin_id=origin_id, operation=operation)
        return preview

    def _release(self, preview_id: str) -> None:
        with self._lock:
            self._previews.pop(preview_id, None)

    def _applied(self, preview: Preview, *, warnings: Sequence[str]) -> dict[str, Any]:
        return {
            "applied": True,
            "origin_id": preview.origin_id,
            "checkpoint_id": preview.checkpoint_id,
            "draft": self.draft(preview.origin_id),
            "warnings": [{"message": message} for message in warnings],
        }

    def _failed_install(
        self,
        failure: Exception,
        *,
        operation: str,
        origin_id: str,
        checkpoint_id: str,
        reported: set[str],
    ) -> tuple[str, bool] | None:
        """The refusal an apply or a restore answers for its own install that
        failed for a reason a retry can fix, and whether it had committed;
        `None` for any other failure.

        `reported` holds the stages this call's own run entered: the install
        reports `committing` as its commit begins and `finishing` once the
        commit is durable. An install whose run began its commit and whose
        marker still names it in `finishing` is unfinished — no other install
        of this origin runs while the call holds the origin's turn: it is
        recorded for the watcher's retry of its remaining placements, and the
        marker holds every store connection until one succeeds. One whose run
        reported `finishing` and whose marker has gone finished, and what
        failed came after it. An install that never committed was discarded,
        so nothing was installed: an `OSError`, or SQLite's report of a full,
        read-only or failing disk or a busy database.
        """
        name = _OPERATION_NAMES.get(operation, operation)
        if "committing" in reported:
            marker = self._store.get_sharing_install_state()
            if (
                marker is not None
                and marker["phase"] == "finishing"
                and str(marker["operation"]) == operation
                and str(marker["origin_id"]) == origin_id
                and str(marker["checkpoint_id"]) == checkpoint_id
            ):
                self._keep_unfinished(marker, failure)
                return (
                    f"The {name} of checkpoint {checkpoint_id[:12]} has committed, "
                    f"but placing its files failed: {failure}. The engine keeps "
                    "retrying; until a retry succeeds, every read and write of this "
                    "workspace waits for it.",
                    True,
                )
        if "finishing" in reported:
            return (
                f"The {name} of checkpoint {checkpoint_id[:12]} is installed, but "
                f"the work after it failed: {failure}. The engine completes that "
                "work at its next start.",
                True,
            )
        if isinstance(failure, (OSError, sqlite3.OperationalError)):
            return (
                f"The {name} of checkpoint {checkpoint_id[:12]} installed nothing: "
                f"{failure}. The workspace is as it was; try it again.",
                False,
            )
        return None

    def _failed_push(self, attempt_id: str, failure: Exception) -> dict[str, Any]:
        """The refusal a Push answers for a failure of this machine's own.

        The attempt keeps the state it reached, the failure written into its
        `detail` where the attempt reads; a write of the detail that fails is
        passed over. The answer carries the attempt read back after that
        write, or none where it cannot be read. A `published` attempt has its
        checkpoint in the origin, and a retry of the Push records it; an
        `abandoned` one takes no retry, and the Push is previewed again.
        """
        state: str | None
        try:
            row = self._store.get_sharing_publish_attempt(attempt_id)
            state = None if row is None else str(row["state"])
        except (OSError, sqlite3.Error, OpenPhysicsError):
            state = None
        if state is not None:
            try:
                self._store.set_sharing_publish_attempt_state(
                    attempt_id,
                    state,
                    # A Push attempt's detail after a local failure.
                    detail=f"this machine failed while the attempt was {state}: {failure}",
                )
            except (OSError, sqlite3.Error, OpenPhysicsError):
                pass
        attempt: dict[str, Any] | None
        try:
            attempt = self._attempt_view(attempt_id)
        except (OSError, sqlite3.Error, OpenPhysicsError):
            attempt = None
        if attempt is not None and attempt["state"] == "published":
            # A Push whose attempt is published and whose recording failed.
            message = (
                f"Checkpoint {attempt['checkpoint_id'][:12]} was pushed to the origin, but recording it in this workspace failed: {failure}. Retry the Push to record it; until then this origin's draft takes no other change."
            )
        elif attempt is not None and attempt["state"] == "abandoned":
            # A Push that failed locally once its attempt was abandoned.
            message = (
                f"The Push did not finish: {failure}. The attempt is abandoned; preview the Push again."
            )
        else:
            # A Push that failed locally in any other state.
            message = (
                f"The Push did not finish: {failure}. The attempt is kept as it stands; a retry resumes it."
            )
        return {"ok": False, "errors": [{"message": message}], "attempt": attempt}

    def _attempt_view(self, attempt_id: str) -> dict[str, Any] | None:
        row = self._store.get_sharing_publish_attempt(attempt_id)
        if row is None:
            return None
        return {
            "attempt_id": str(row["attempt_id"]),
            "checkpoint_id": str(row["checkpoint_id"]),
            "state": str(row["state"]),
            "detail": row.get("detail"),
        }

    def _diff_side(
        self, selection: str, progress: Progress = NO_PROGRESS
    ) -> tuple[ComparableState, Materialization | None]:
        """One Diff side: the workspace under every scope key, or a checkpoint
        with the materialization it is read from."""
        if selection == WORKSPACE_LABEL:
            return (
                comparable_workspace(self._store, self._paths, bookkeeping.SCOPE_KEYS),
                None,
            )
        origin_id, separator, checkpoint_id = str(selection).partition(":")
        if not separator or not is_origin_id(origin_id):
            raise ValidationError(
                "A Diff side is 'workspace' or '<origin_id>:<checkpoint_id>', "
                f"not {selection!r}."
            )
        name = require_object_hash(checkpoint_id, what="checkpoint id")
        return self._checkpoint_side(self._available_handle(origin_id), name, progress)

    def _checkpoint_side(
        self, handle: OriginStore, checkpoint_id: str, progress: Progress = NO_PROGRESS
    ) -> tuple[ComparableState, Materialization]:
        with self._materialize_lock:
            materialization = materialize(handle, checkpoint_id, self._paths, progress=progress)
        return (
            comparable_checkpoint(materialization, materialization.checkpoint.manifest.scope),
            materialization,
        )

    # --- discovery ------------------------------------------------------------

    def discovery_pass(self) -> DiscoveryReport:
        """Read every attached origin once, as the daemon's watcher does.

        An origin's classifications or note signatures that differ from the
        ones this watcher last recorded for it bump `sharing_checkpoints` once
        for that origin, and a change in whether its bound folder holds it bumps
        `sharing_origins`. The time of each read is kept here; the row's
        `last_seen_at` is written by a
        pass that writes anyway, and otherwise once its last write is
        `_SEEN_WRITE_SECONDS` behind the reads.

        What a pass observed becomes the watcher's record only once the write
        carrying its bumps has returned, so a pass whose write raises leaves
        the change for the next pass to observe and bump.

        A pass reads every origin. An origin whose folder goes, or whose origin
        file no longer reads, while the pass reads it — its scan, its note
        signatures, its checkpoints' headers — is recorded as unavailable. Any
        other failure of one origin's read leaves that origin's record as it
        was, the pass goes on to the next origin, and the first such failure
        is raised once every origin is read; a store write that raises is
        raised as it comes.

        The report names, with its detail, each origin a checkpoint of which
        met a local failure in the pass, for the daemon's log.
        """
        with self._pass_lock:
            rows = self._store.list_sharing_origins()
            attached = {str(row["origin_id"]) for row in rows}
            with self._lock:
                for gone in set(self._watch) - attached:
                    del self._watch[gone]
            changed: list[str] = []
            moved: list[str] = []
            failed: list[tuple[str, str]] = []
            kept: Exception | None = None
            for row in rows:
                origin_id = str(row["origin_id"])
                with self._lock:
                    watch = self._watch.setdefault(origin_id, _OriginWatch())
                handle = self._open(origin_id)
                arrivals = None
                states, warned, noted = watch.states, watch.warned, watch.notes
                read_at: str | None = None
                try:
                    if handle is not None and _holds(handle, origin_id):
                        try:
                            arrivals = scan_origin(handle)
                            notes = note_signatures(handle)
                            if not _holds(handle, origin_id):
                                # The folder went during the scan, which then
                                # read its checkpoints and notes as gone.
                                arrivals = None
                            if arrivals is not None:
                                states, warned, noted = self._observed(
                                    handle, watch, arrivals, notes
                                )
                                read_at = utc_now()
                        except (OriginUnavailableError, ValidationError):
                            arrivals = None
                            states, warned, noted = watch.states, watch.warned, watch.notes
                            read_at = None
                except Exception as failure:
                    if kept is None:
                        kept = failure
                    continue
                available = arrivals is not None
                came_or_went = (
                    watch.available is not None and watch.available != available
                )
                seen_at: str | None = None
                if read_at is not None:
                    watch.seen_at = read_at
                observed = (
                    states != watch.states or warned != watch.warned or noted != watch.notes
                )
                if arrivals is not None and (
                    observed or came_or_went or _seen_write_due(watch)
                ):
                    seen_at = watch.seen_at
                elif arrivals is None and came_or_went:
                    # The folder stopped holding the origin: the row keeps the
                    # last read that reached it.
                    seen_at = watch.seen_at
                if seen_at is not None or observed or came_or_went:
                    try:
                        self._store.note_sharing_discovery(
                            origin_id,
                            seen_at=seen_at,
                            checkpoints=observed,
                            availability=came_or_went,
                        )
                    except NotFoundError:
                        # Detached while this pass was reading it.
                        continue
                    if seen_at is not None:
                        watch.written_seen_at = seen_at
                watch.available = available
                watch.states, watch.warned, watch.notes = states, warned, noted
                if came_or_went:
                    moved.append(origin_id)
                if observed:
                    changed.append(origin_id)
                local = next(
                    (arrival for arrival in (arrivals or {}).values() if arrival.local_failure),
                    None,
                )
                if local is not None:
                    failed.append((origin_id, local.detail))
            if kept is not None:
                raise kept
            return DiscoveryReport(
                checkpoints_changed=tuple(changed),
                availability_changed=tuple(moved),
                local_failures=tuple(failed),
            )

    def flush_seen(self) -> None:
        """Write each folder's last read that the row does not hold yet.

        The daemon's stop: the next process reads the row, and a clean stop
        leaves it at the watcher's last read.
        """
        with self._pass_lock:
            with self._lock:
                unwritten = [
                    (origin_id, watch)
                    for origin_id, watch in self._watch.items()
                    if watch.seen_at is not None
                    and watch.seen_at != watch.written_seen_at
                ]
            for origin_id, watch in unwritten:
                try:
                    self._store.note_sharing_discovery(origin_id, seen_at=watch.seen_at)
                except NotFoundError:
                    continue
                watch.written_seen_at = watch.seen_at

    def _observed(
        self,
        handle: OriginStore,
        watch: _OriginWatch,
        arrivals: Mapping[str, Arrival],
        notes: Mapping[str, tuple[int, int]] | None,
    ) -> tuple[dict[str, str], dict[str, tuple[Any, ...] | None], dict[str, tuple[int, int]]]:
        """What a pass classified, with its `database_modified` warnings, and
        the note signatures it took, each `complete` checkpoint's header read.
        Note signatures the pass could not take (``None``) are the last
        recorded: a `notes/` that cannot be read changes nothing the pass
        reports."""
        states = {checkpoint_id: arrival.state for checkpoint_id, arrival in arrivals.items()}
        # Two modified databases can both classify as complete under the same
        # checkpoint ID. A reader of the earlier materialization must refresh.
        warned = {
            checkpoint_id: handle.arrival_source(checkpoint_id)
            for checkpoint_id, arrival in arrivals.items()
            if arrival.database_modified
        }
        for checkpoint_id, state in states.items():
            if state == "complete":
                self._header(handle, checkpoint_id)
        return states, warned, dict(watch.notes if notes is None else notes)

    # --- arrival notifications -------------------------------------------------

    def arrivals(self, acked: Iterable[str]) -> list[dict[str, Any]]:
        """The arrival notifications, one per origin and collaborator name.

        Each lists, oldest first, the checkpoints of one attached origin the
        watcher last found `complete` that carry the name, that the workspace
        has not considered or published there, and that no dismissed item
        listed. `item_id` is the notification's attention item id.
        """
        labels = {
            str(row["origin_id"]): str(row["label"])
            for row in self._store.list_sharing_origins()
        }
        with self._lock:
            watched = {
                origin_id: dict(watch.states)
                for origin_id, watch in self._watch.items()
                if origin_id in labels
            }
        dismissed = _dismissed_arrivals(acked)
        notifications: list[dict[str, Any]] = []
        for origin_id, states in sorted(watched.items()):
            complete = sorted(
                checkpoint_id
                for checkpoint_id, state in states.items()
                if state == "complete"
                and checkpoint_id not in dismissed.get(origin_id, ())
            )
            if not complete:
                continue
            considered = self._considered(origin_id)
            pending: dict[str, list[tuple[str, str]]] = {}
            for checkpoint_id in complete:
                cached = self._headers.get((origin_id, checkpoint_id))
                header = cached[1] if cached is not None else None
                if (
                    checkpoint_id in considered
                    or header is None
                    or not header.collaborator_name
                    or not header.created_at
                ):
                    continue
                pending.setdefault(header.collaborator_name, []).append(
                    (header.created_at, checkpoint_id)
                )
            for name in sorted(pending):
                listed = sorted(pending[name])
                notifications.append(
                    {
                        "item_id": arrival_item_id(
                            origin_id, [checkpoint_id for _, checkpoint_id in listed]
                        ),
                        "origin_id": origin_id,
                        "origin_label": labels[origin_id],
                        "collaborator_name": name,
                        "checkpoints": [
                            {"checkpoint_id": checkpoint_id, "created_at": created_at}
                            for created_at, checkpoint_id in listed
                        ],
                    }
                )
        return notifications

    def _considered(self, origin_id: str) -> set[str]:
        """The checkpoints of this origin the workspace has considered or published.

        The draft's `covered_sources`, with its base and pending sources as the
        answer while the history they name is still arriving, and every
        checkpoint a Push from this workspace published there.
        """
        try:
            draft = bookkeeping.read_draft(self._store, origin_id)
        except NotFoundError:
            return set()
        considered = {pending.source_checkpoint for pending in draft.pending_sources}
        if draft.base_checkpoint:
            considered.add(draft.base_checkpoint)
        considered.update(self._store.locally_published_checkpoints(origin_id))
        handle = self._open(origin_id)
        if handle is not None:
            try:
                considered.update(history.covered_sources(handle, draft))
            except (OpenPhysicsError, OSError):
                pass
        return considered

    # --- handles and views ----------------------------------------------------

    def _origin_row(self, origin_id: str) -> dict[str, Any]:
        row = self._store.get_sharing_origin(origin_id)
        if row is None:
            raise NotFoundError(f"Sharing origin not found: {origin_id}")
        return row

    def _open(self, origin_id: str) -> OriginStore | None:
        """The process's handle on the origin, or `None` with no folder bound."""
        try:
            return bookkeeping.open_origin(self._store, origin_id)
        except (NotFoundError, OriginUnavailableError):
            return None

    def _available_handle(self, origin_id: str) -> OriginStore:
        """The origin's handle, refused unless its bound folder holds it."""
        handle = bookkeeping.open_origin(self._store, origin_id)
        if not _holds(handle, origin_id):
            raise OriginUnavailableError(
                f"The folder bound to sharing origin {origin_id} does not hold it: "
                f"{handle.root}"
            )
        return handle

    def _attach(self, origin: OriginStore, root: Path, *, expected: str | None = None) -> dict[str, Any]:
        identity = origin.identity()
        if expected is not None and identity.origin_id != expected:
            raise ValidationError(
                f"The selected folder holds origin {identity.origin_id}, not {expected}; "
                f"locate the folder that holds {expected}."
            )
        bookkeeping.attach_origin(self._store, identity, root)
        row = self._origin_row(identity.origin_id)
        return {"origin": self._origin_view(row), "draft": self._draft_view(row)}

    def _origin_view(self, row: Mapping[str, Any]) -> dict[str, Any]:
        origin_id = str(row["origin_id"])
        audience = str(row["audience"])
        handle = self._open(origin_id)
        with self._lock:
            watch = self._watch.get(origin_id)
            seen_at = watch.seen_at if watch is not None else None
        return {
            "origin_id": origin_id,
            "label": row["label"],
            "audience": audience,
            "format_version": int(row["format_version"]),
            "scope_ceiling": list(
                bookkeeping.scope_ceiling(audience)  # type: ignore[arg-type]
            ),
            "folder": row.get("folder_path"),
            "available": handle is not None and _holds(handle, origin_id),
            "attached_at": row["attached_at"],
            "last_seen_at": seen_at or row.get("last_seen_at"),
        }

    def _draft_view(self, origin_row: Mapping[str, Any]) -> dict[str, Any]:
        origin_id = str(origin_row["origin_id"])
        row = self._store.get_sharing_draft(origin_id)
        if row is None:
            raise NotFoundError(f"Sharing origin has no draft: {origin_id}")
        draft = bookkeeping.read_draft(self._store, origin_id)
        audience = str(origin_row["audience"])
        with self._workspace_names() as name:
            pending_sources = [
                {
                    "pending_source_id": pending.pending_source_id,
                    "source": pending.source_checkpoint,
                    "kind": pending.kind,
                    "scope": list(pending.scope),
                    "revisit": pending.revisit,
                    "research_published": pending.research_published,
                    "considered_at": pending.considered_at,
                    "units": [_disposition_json(unit, name) for unit in pending.units],
                }
                for pending in draft.pending_sources
            ]
        return {
            "origin_id": origin_id,
            "base": (
                {
                    "checkpoint_id": draft.base_checkpoint,
                    "scope": list(draft.base_scope),
                    "adopted_at": row.get("base_adopted_at"),
                }
                if draft.base_checkpoint
                else None
            ),
            "scope": list(draft.scope),
            "scope_ceiling": list(
                bookkeeping.scope_ceiling(audience)  # type: ignore[arg-type]
            ),
            "updated_at": row["updated_at"],
            "pending_sources": pending_sources,
        }

    def _checkpoint_row(
        self, handle: OriginStore, arrival: Arrival, published: set[str],
    ) -> dict[str, Any]:
        header = self._header(handle, arrival.checkpoint_id) or _Header()
        # The warning qualifies `complete`, which
        # is sticky, so a row shows it with that state alone.
        modified = arrival.state == "complete" and arrival.database_modified
        return {
            "checkpoint_id": arrival.checkpoint_id,
            "arrival": arrival.state,
            "detail": arrival.detail or None,
            "database_modified": modified,
            "database_warning": (
                operations.database_warning(arrival.checkpoint_id) if modified else None
            ),
            "collaborator_name": header.collaborator_name,
            "created_at": header.created_at,
            "created_with": _created_with_json(header.created_with),
            "parents": ([edge.source for edge in header.edges if edge.kind == "full"]
                        if header.edges is not None else None),
            "source_edges": ([_source_edge(edge) for edge in header.edges]
                             if header.edges is not None else None),
            "locally_published": arrival.checkpoint_id in published,
            "scope": list(header.scope) if header.scope is not None else None,
            "note": asdict(handle.read_note(arrival.checkpoint_id)),
        }

    @contextmanager
    def _workspace_names(self) -> Iterator[Callable[[str, str], str]]:
        """Display names read from the current workspace in one read transaction,
        each unit read once; a unit it does not hold is named by its identity."""
        context = CaptureContext(store=self._store, paths=self._paths, scope=bookkeeping.SCOPE_KEYS)
        with self._store.read_transaction() as connection:
            read = _context_read(replace(context, connection=connection))
            yield lambda family, unit_id: display_name(family, unit_id, read)

    def _header(self, handle: OriginStore, checkpoint_id: str) -> _Header | None:
        """A verified manifest's header, bound to its containing origin."""
        key = (handle.identity().origin_id, checkpoint_id)
        # Classification and the manifest header must name the same generation.
        # The database is the final component and cannot affect manifest roles.
        source = handle.arrival_source(checkpoint_id)
        generation = source[:-1] if source is not None else ()
        cached = self._headers.get(key)
        if generation and cached is not None and cached[0] == generation:
            return cached[1]
        header = _read_header(handle, checkpoint_id)
        if header is not None and generation:
            self._headers[key] = (generation, header)
        else:
            self._headers.pop(key, None)
        return header


# --- helpers ------------------------------------------------------------------


def _refuse_another_operation(preview: Preview, *, origin_id: str, operation: str) -> None:
    """Refuse a held preview named under another origin or operation."""
    if preview.origin_id != origin_id or preview.operation != operation:
        raise ValidationError(
            f"Preview {preview.preview_id} was prepared as a "
            f"{_OPERATION_NAMES.get(preview.operation, preview.operation)} of origin "
            f"{preview.origin_id}, not a {_OPERATION_NAMES.get(operation, operation)} "
            f"of {origin_id}."
        )


def _preview_view(preview: Preview) -> dict[str, Any]:
    """A held Pull or Move Base preview, as the preview routes answer it: each
    unit it names beside its display name, and each incoming side beside the
    checkpoint it is and the collaborator name its manifest carries."""
    plan: ReconciliationPlan = preview.plan  # type: ignore[assignment]
    names = reconcile.plan_names(plan)
    comparison = preview.comparison if preview.operation == "pull" else None
    return {
        "preview_id": preview.preview_id,
        "answers": dict(preview.choices),
        "operation": preview.operation,
        "origin_id": preview.origin_id,
        "checkpoint_id": preview.checkpoint_id,
        "base": preview.draft.base_checkpoint,
        "scope": list(preview.scope),
        "revisit": preview.revisit,
        "trust_policy": preview.policy,
        "prefer_source": preview.prefer_source,
        "notice": preview.notice or None,
        "running_agents": {
            "goals": [
                {"id": target_id, "label": label}
                for target_id, label in preview.running_agents.goals
            ],
            "main_sessions": list(preview.running_agents.main_sessions),
        },
        "database_modified": preview.database_modified,
        "database_warning": (
            operations.database_warning(preview.checkpoint_id)
            if preview.database_modified
            else None
        ),
        "modified_checkpoints": [
            {"checkpoint_id": checkpoint_id, "warning": operations.database_warning(checkpoint_id)}
            for checkpoint_id in preview.modified_reads
        ],
        "comparison": (
            None
            if comparison is None
            else {
                "research": list(comparison.research),
                "scopes": {
                    str(key): list(ids) for key, ids in sorted(comparison.scopes.items())
                },
                "units": [
                    {**_named_ref(unit, names), "checkpoints": list(ids)}
                    for unit, ids in sorted(
                        comparison.units.items(),
                        key=lambda item: (item[0].family, item[0].unit_id),
                    )
                ],
                "ambiguous": comparison.ambiguous,
            }
        ),
        "carried": [_named_ref(unit, names) for unit in preview.carried],
        "sides": _sides_view(preview),
        "plan": _plan_json(plan, names),
        "choices": [
            _choice_json(plan.choices[choice_id], plan, names) for choice_id in sorted(plan.choices)
        ],
        "unresolved": list(plan.unresolved),
    }


def _sides_view(preview: Preview) -> list[dict[str, Any]]:
    """Each incoming side the plan names: its origin and checkpoint, and the
    collaborator name the checkpoint's manifest carries."""
    plan: ReconciliationPlan = preview.plan  # type: ignore[assignment]
    read = {
        f"{materialization.checkpoint.manifest.origin}:{checkpoint_id}": materialization
        for checkpoint_id, materialization in preview.materializations.items()
    }
    sides = []
    for label in plan.sources:
        materialization = read.get(label)
        if materialization is None:
            continue
        checkpoint = materialization.checkpoint
        sides.append({
            "side": label,
            "origin_id": checkpoint.manifest.origin,
            "checkpoint_id": checkpoint.checkpoint_id,
            "collaborator_name": checkpoint.manifest.collaborator_name,
        })
    return sides


def _plan_json(plan: ReconciliationPlan, names: reconcile.PlanNames) -> dict[str, Any]:
    """A reconciliation plan without the planner's own basis, each unit it names
    beside its display name: inline beside a listed reference, and in `names`
    for each unit its maps key."""
    keyed = [
        *plan.selections, *plan.label_renames, *plan.non_ordered, *plan.writes,
        *(f"node:{uid}" for uid in plan.assessments),
        *(
            f"node:{concern['counterpart']}"
            for assessment in plan.assessments.values()
            for concern in assessment.get("concerns") or ()
            if isinstance(concern, Mapping) and isinstance(concern.get("counterpart"), str)
        ),
    ]
    return {
        "sources": list(plan.sources),
        "selections": dict(plan.selections),
        "substitutions": [
            {
                **_event_json(event),
                "from_name": names.source_name(event.member_family, event.source_ref),
                "to_name": names.name(event.member_family, str(event.local_ref)),
                "continues": names.held(event.member_family, str(event.local_ref)),
            }
            for event in plan.substitutions
        ],
        "removals": [
            {**_event_json(event), "name": names.name(event.member_family, event.source_ref)}
            for event in plan.removals
        ],
        "label_renames": dict(plan.label_renames),
        "renames": [
            *(
                _rename_json(key, label, names)
                for key, label in plan.label_renames.items()
                if not names.held(*key.split(":", 1))
            ),
            *(
                {
                    "family": family, "id": unit_id, "from": before, "to": after,
                    "held": True, "holder": None,
                }
                for family, unit_id, before, after in names.relabelled()
            ),
        ],
        "assessments": _plain(plan.assessments),
        "non_ordered": _plain(plan.non_ordered),
        "writes": _plain(plan.writes),
        "deletions": [_named_ref(unit, names) for unit in plan.deletions],
        "conflicts": [list(answers) for answers in plan.conflicts],
        "names": {
            key: names.name(family, unit_id)
            for key in dict.fromkeys(keyed)
            for family, _, unit_id in (key.partition(":"),)
        },
    }


def _rename_json(key: str, label: str, names: reconcile.PlanNames) -> dict[str, Any]:
    """One label rename of an incoming unit: the unit, the label it carried and
    the one the plan gives it, and the workspace's unit that keeps the label it
    carried."""
    family, _, unit_id = key.partition(":")
    before = names.renamed_from(key) or label
    holder = names.label_holder(family, before, besides=unit_id)
    return {
        "family": family,
        "id": unit_id,
        "from": before,
        "to": label,
        "held": False,
        "holder": None if holder is None else _named_ref(UnitRef(family, holder), names),
    }


def _choice_json(
    choice: Choice, plan: ReconciliationPlan, names: reconcile.PlanNames
) -> dict[str, Any]:
    labels = list(dict.fromkeys(
        str(content.get("label") or content.get("title"))
        for row in reconcile.inspect_choice(plan, choice.choice_id)
        if row["role"] == "Selected record" and (content := row["content"])
        and (content.get("label") or content.get("title"))
    ))
    unit: dict[str, Any] = _named_ref(choice.unit, names)
    becomes = names.becomes(choice.unit.family, choice.unit.unit_id)
    if becomes is not None:
        unit["becomes"] = becomes
    return {
        "choice_id": choice.choice_id,
        "labels": labels,
        "kind": choice.kind,
        "unit": unit,
        "options": list(choice.options),
        "default": choice.default,
        "selected": choice.selected,
        "sources": list(choice.sources),
        "contribution": (
            None if choice.contribution is None else _named_ref(choice.contribution, names)
        ),
        "fields": list(choice.fields),
        "related": None if choice.related is None else _named_ref(choice.related, names),
        "copies": [
            _named_ref(copy, names)
            for copy in names.kept_copies(choice.unit.family, choice.unit.unit_id)
        ] if choice.choice_id.startswith("unit:") else [],
        "keep_both_withheld": choice.keep_both_withheld,
    }


def _event_json(event: IdentityEvent) -> dict[str, Any]:
    """An identity event in the dispositions' shape."""
    if event.kind == "substitution":
        return {"family": event.member_family, "from": event.source_ref, "to": event.local_ref}
    return {"family": event.member_family, "id": event.source_ref, "decision": event.decision}


def _ref_json(unit: UnitRef) -> dict[str, str]:
    return {"family": unit.family, "id": unit.unit_id}


def _named_ref(unit: UnitRef, names: reconcile.PlanNames) -> dict[str, str]:
    """A unit reference beside the display name the plan gives it."""
    return {**_ref_json(unit), "name": names.name(unit.family, unit.unit_id)}


def _plain(value: Any) -> Any:
    """Mappings as objects and sequences as lists, all the way down."""
    if isinstance(value, Mapping):
        return {str(key): _plain(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(item) for item in value]
    return value


def _diff_view(result: DiffResult) -> dict[str, Any]:
    """A Diff result as `GET /sharing/diff` and `share.diff` answer it, each
    entry beside its display name."""
    return {
        "left": result.left,
        "right": result.right,
        "families": {
            name: {
                "coverage": family.coverage,
                "added": [_diff_entry(entry, result.names, result.side_units) for entry in family.added],
                "removed": [_diff_entry(entry, result.names, result.side_units) for entry in family.removed],
                "changed": [_diff_entry(entry, result.names, result.side_units) for entry in family.changed],
            }
            for name, family in result.families.items()
        },
    }


def _diff_entry(
    entry: UnitRef | UnitDiff | FileDiff, names: Mapping[tuple[str, str], str],
    side_units: Mapping[tuple[str, str], tuple[UnitRef | None, UnitRef | None]],
) -> dict[str, Any]:
    if isinstance(entry, FileDiff):
        unit_id = file_unit_id(entry.anchor, entry.path)
        named = {
            "family": entry.family,
            "anchor": anchor_to_json(entry.anchor),
            "path": entry.path,
            "name": names.get((entry.family, unit_id), entry.path),
        }
        key = (entry.family, unit_id)
    else:
        ref = entry.unit if isinstance(entry, UnitDiff) else entry
        key = (ref.family, ref.unit_id)
        named = {**_ref_json(ref), "name": names.get(key, ref.unit_id)}
        if isinstance(entry, UnitDiff):
            named["fields"] = list(entry.fields)
    left, right = side_units.get(key, (None, None))
    if left is not None:
        named["left_unit"] = _ref_json(left)
    if right is not None:
        named["right_unit"] = _ref_json(right)
    return named


def _seen_write_due(watch: _OriginWatch) -> bool:
    """Whether the row's `last_seen_at` needs this pass's read: never written by
    this process, or `_SEEN_WRITE_SECONDS` behind the read."""
    if watch.written_seen_at is None or watch.seen_at is None:
        return True
    written = _moment(watch.written_seen_at)
    seen = _moment(watch.seen_at)
    if written is None or seen is None:
        return True
    return abs((seen - written).total_seconds()) >= _SEEN_WRITE_SECONDS


def _moment(value: str) -> datetime | None:
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def arrival_item_id(origin_id: str, checkpoint_ids: Iterable[str]) -> str:
    """The attention item id of an arrival notification listing these checkpoints."""
    return f"{ARRIVAL_ITEM_PREFIX}{origin_id}:{','.join(sorted(checkpoint_ids))}"


def _dismissed_arrivals(acked: Iterable[str]) -> dict[str, set[str]]:
    """The checkpoints dismissed arrival items listed, by origin.

    The ack endpoint takes any id, so one that is not an arrival id of the
    right shape is not an arrival dismissal.
    """
    dismissed: dict[str, set[str]] = {}
    for item_id in acked:
        if not item_id.startswith(ARRIVAL_ITEM_PREFIX):
            continue
        origin_id, separator, listed = item_id[len(ARRIVAL_ITEM_PREFIX):].partition(":")
        checkpoint_ids = listed.split(",") if listed else []
        if (
            not separator
            or not is_origin_id(origin_id)
            or not checkpoint_ids
            or not all(is_object_hash(checkpoint_id) for checkpoint_id in checkpoint_ids)
        ):
            continue
        dismissed.setdefault(origin_id, set()).update(checkpoint_ids)
    return dismissed


def _holds(handle: OriginStore, origin_id: str) -> bool:
    """Whether the handle's folder holds this origin's identity file now."""
    try:
        return handle.identity().origin_id == origin_id
    except (OriginUnavailableError, ValidationError, OSError):
        return False


def _folder_path(folder: str) -> Path:
    """The absolute path an origin folder names; any other string is refused.

    The value must be UTF-8 text without a NUL and expand to an absolute path.
    """
    refusal = ValidationError(f"An origin folder must be an absolute path: {folder!r}.")
    if not is_text(folder) or "\x00" in folder:
        raise refusal
    root = expand_user(folder)
    if not root.is_absolute():
        raise refusal
    return root


def _source_edge(entry: ProvenanceEntry) -> dict[str, Any]:
    """Project the roles of a verified source without retaining unit dispositions."""
    edge: dict[str, Any] = {"source": entry.source, "kind": entry.kind, "order": entry.order}
    if entry.adopted_scope is not None:
        edge.update(adopted_scope=list(entry.adopted_scope),
                    considered_scope=list(entry.considered_scope or ()),
                    considered_kind=entry.considered_kind)
    return edge


def _read_header(handle: OriginStore, checkpoint_id: str) -> _Header | None:
    """The listing fields of a manifest that verifies against its id.

    An `unsupported` manifest verifies but does not decode; its collaborator
    name, `created_at` and `created_with` are read where it gives them the
    shapes this build's manifest does and its origin envelope identifies the
    containing origin.
    """
    try:
        with open_regular(handle.checkpoint_path(checkpoint_id)) as file:
            raw = file.read()
    except OSError:
        return None
    try:
        manifest = parse_checkpoint(checkpoint_id, raw)
        handle.require_checkpoint_origin(manifest)
    except CheckpointUnsupportedError:
        return _unsupported_header(raw, handle.identity().origin_id)
    except (CheckpointInvalidError, ValidationError):
        return None
    return _Header(
        collaborator_name=manifest.collaborator_name,
        created_at=manifest.created_at,
        created_with=(manifest.created_with.backend, manifest.created_with.frontend),
        edges=tuple(replace(entry, units=(), scope=()) for entry in manifest.provenance),
        scope=tuple(manifest.scope),
    )


def _unsupported_header(raw: bytes, containing_origin: str) -> _Header:
    """What a manifest this build does not read names of its listing fields: the
    collaborator name, `created_at` and `created_with`, each where it has the
    shape this build's manifest gives it, since a later build made it. The
    stable origin envelope must identify the containing origin before any
    metadata is exposed; an unknown envelope answers an empty header."""
    try:
        payload = json.loads(raw)
    except ValueError:
        return _Header()
    if not isinstance(payload, Mapping) or payload.get("origin") != containing_origin:
        return _Header()
    name = payload.get("collaborator_name")
    created_at = payload.get("created_at")
    made = payload.get("created_with")
    created_with: tuple[str, str | None] | None = None
    if isinstance(made, Mapping) and is_text(made.get("backend")):
        frontend = made.get("frontend")
        if frontend is None or is_text(frontend):
            created_with = (made["backend"], frontend)
    return _Header(
        collaborator_name=name if is_text(name) else None,
        created_at=created_at if is_text(created_at) else None,
        created_with=created_with,
    )


def _created_with_json(created_with: tuple[str, str | None] | None) -> dict[str, Any] | None:
    """A listing row's `created_with`: the versions of the system that made the
    Push, the frontend `None` where no frontend spawned its daemon."""
    if created_with is None:
        return None
    backend, frontend = created_with
    return {"backend": backend, "frontend": frontend}


def _contents_rows(state: ComparableState, *, related: bool) -> list[dict[str, Any]]:
    """A checkpoint side's contents listing, each unit as a row in the order
    its family's payloads are read: family, identity, shape and display name,
    and with ``related`` the units a record's references name."""
    payloads = state_payloads(state)
    held: dict[str, dict[str, Mapping[str, Any]]] = {}
    for family, units in payloads.items():
        held.setdefault(logical_family(family), {}).update(units)

    def read(family: str, unit_id: str) -> Mapping[str, Any] | None:
        return (held.get(logical_family(family)) or {}).get(unit_id)

    rows = []
    for family, units in payloads.items():
        shape = SHAPE_BY_FAMILY[family]
        for unit_id, payload in units.items():
            row: dict[str, Any] = {
                "family": family,
                "id": unit_id,
                "shape": shape,
                "name": display_name(family, unit_id, read),
            }
            if related:
                named = (
                    dict.fromkeys(
                        (referred, referred_id)
                        for _, referred, referred_id in unit_references(family, payload, read)
                    )
                    if shape == "unit" else {}
                )
                row["related"] = [
                    {"family": referred, "id": referred_id} for referred, referred_id in named
                ]
            rows.append(row)
    return rows


def _modified_view(materializations: Iterable[Materialization]) -> dict[str, Any]:
    """A read's `database_modified` and `database_warning`: whether any
    checkpoint it read was read though its database does not hash to its
    manifest's value, and the warning then, one sentence per such checkpoint."""
    modified = [
        materialization.checkpoint.checkpoint_id
        for materialization in materializations
        if materialization.database_modified
    ]
    return {
        "database_modified": bool(modified),
        "database_warning": (
            " ".join(operations.database_warning(checkpoint_id) for checkpoint_id in modified)
            if modified
            else None
        ),
    }


def _asking(question: DatabaseModifiedError) -> dict[str, Any]:
    """The refusal an apply or a restore answers where it asks the user
    whether to load a checkpoint whose database was changed outside OpenPhysics:
    the warning, marked so a client puts the question and re-sends with the
    answer."""
    return {"ok": False, "errors": [{"message": str(question)}], "database_modified": True}


def _published_counts(paths: ProjectPaths, attempt: PublishAttempt) -> dict[str, int]:
    """What a previewed Push's database holds, read from the database its
    preview built in the attempt's staging: the units of its unit families, the
    settings families' in its manifest among them; the files of its file
    families; and its directory units.

    The staged database is decompressed into a directory of its own and read
    there through the family readers, as a materialization is read, then
    removed.
    """
    manifest = attempt.manifest
    staged = staged_database_path(paths, attempt.attempt_id)
    scope = set(manifest.scope)
    with tempfile.TemporaryDirectory(prefix="openphysics-push-counts-") as scratch:
        copy = database.DatabaseDirectoryPaths(Path(scratch))
        _, fault = database.unpack(staged, copy.db_path, manifest.database.raw_size)
        if fault is not None:
            raise ValidationError(
                f"The staged database of this Push cannot be read: {fault}. Preview "
                "the Push again."
            )
        copy.config_path.write_text("{}\n", encoding="utf-8")
        store = OpenPhysicsStore(copy)
        units = len(manifest.settings)
        with store.read_transaction() as connection:
            context = CaptureContext(
                store=store,
                paths=copy,
                scope=tuple(manifest.scope),
                origin_id=manifest.origin,
                connection=connection,
            )
            for name, family in FAMILY_REGISTRY.items():
                key = SCOPE_KEY_BY_FAMILY.get(name)
                if family.shape != "unit" or name in SETTINGS_FAMILIES:
                    continue
                if key is not None and key not in scope:
                    continue
                units += len(tuple(family.unit_ids(context)))
            files = connection.execute("SELECT count(*) FROM checkpoint_files").fetchone()[0]
            directories = connection.execute(
                "SELECT count(*) FROM checkpoint_directory_members WHERE path = ''"
            ).fetchone()[0]
    return {"units": units, "files": int(files), "directories": int(directories)}


def _disposition_json(unit: UnitDisposition, name: Callable[[str, str], str]) -> dict[str, Any]:
    """A unit disposition in the manifest's provenance shape, each unit and
    identity it names beside its display name in the workspace."""
    payload: dict[str, Any] = {
        "family": unit.unit.family,
        "id": unit.unit.unit_id,
        "name": name(unit.unit.family, unit.unit.unit_id),
        "disposition": unit.disposition,
    }
    substitutions = sorted(
        (
            {
                "family": event.member_family,
                "from": event.source_ref,
                "to": event.local_ref,
                "from_name": name(event.member_family, event.source_ref),
                "to_name": name(event.member_family, str(event.local_ref)),
            }
            for event in unit.events
            if event.kind == "substitution"
        ),
        key=lambda event: (event["family"], event["from"]),
    )
    removals = sorted(
        (
            {
                "family": event.member_family,
                "id": event.source_ref,
                "decision": event.decision,
                "name": name(event.member_family, event.source_ref),
            }
            for event in unit.events
            if event.kind == "removal"
        ),
        key=lambda event: (event["family"], event["id"]),
    )
    if substitutions:
        payload["substitutions"] = substitutions
    if removals:
        payload["removals"] = removals
    return payload


def _paired_family(family: str, unit_id: str) -> str | None:
    """The other family of the pair ``family`` makes for ``unit_id``: a paper's
    other literature family, and a note file's other note-file family, a note
    file being a file whose unit id's anchor is a `paper_dir`. `None` for any
    other unit, a file under another anchor among them, and for a file unit id
    that does not parse, which the read refuses where it parses the id."""
    if family not in FAMILY_REGISTRY:
        return None
    others = [
        name for name in FAMILY_REGISTRY
        if name != family and logical_family(name) == logical_family(family)
    ]
    if len(others) != 1:
        return None
    if SHAPE_BY_FAMILY[family] == "file":
        try:
            anchor, _ = parse_file_unit_id(unit_id)
        except ValidationError:
            return None
        if anchor.kind != "paper_dir":
            return None
    return others[0]


def _scope_carries(family: str, scope: Sequence[str]) -> bool:
    """Whether a checkpoint under ``scope`` carries ``family``: one with no
    scope key always, an optional one where the scope holds its key."""
    key = SCOPE_KEY_BY_FAMILY.get(family)
    return key is None or key in scope


def _checkpoint_content(
    handle: OriginStore, context: CaptureContext, family: str, unit_id: str
) -> dict[str, Any] | None:
    """A record or a file of ``family`` as the materialization holds it: a
    record as its family's reader reads it, among the family's unit ids; a
    file as the checkpoint's database names it, its size and bytes read from
    its object by the hash the database names. `None` where the family holds
    no such unit; a file unit id that does not parse is refused."""
    if SHAPE_BY_FAMILY[family] == "unit":
        serializer = family_for(family)
        if unit_id not in serializer.unit_ids(context):
            return None
        return dict(serializer.serialize(context, unit_id))
    row = _checkpoint_file_row(context, family, unit_id)
    if row is None:
        return None
    anchor, path = parse_file_unit_id(unit_id)
    object_hash = str(row["object_hash"])
    return {
        "anchor": anchor_to_json(anchor),
        "path": path,
        "object": object_hash,
        **_object_content(handle, object_hash),
    }


def _checkpoint_file_row(
    context: CaptureContext, family: str, unit_id: str
) -> Mapping[str, Any] | None:
    """The checkpoint database's row of a ``family`` file, `None` where it holds
    none; a unit id that does not parse is refused."""
    anchor, path = parse_file_unit_id(unit_id)
    anchor_text = canonical_json(anchor_to_json(anchor)).decode("utf-8")
    return next(
        (
            row
            for row in context.store.list_checkpoint_files()
            if row["family"] == family and row["anchor"] == anchor_text and row["path"] == path
        ),
        None,
    )


def _object_content(handle: OriginStore, object_hash: str) -> dict[str, Any]:
    """A checkpoint's file object as a read carries it: its size, and its bytes,
    read verified, up to the inspection limit."""
    return _sized_content(handle, object_hash, _object_size(handle, object_hash))


def _sized_content(handle: OriginStore, object_hash: str, size: int) -> dict[str, Any]:
    """The object's content at the size its stat gave: its bytes, read
    verified, where they are within the inspection limit."""
    content: dict[str, Any] = {"size": size}
    if size <= _INSPECT_DATA_LIMIT:
        content.update(_bytes_content(member_reader(handle)(object_hash)))
    return content


def _object_size(handle: OriginStore, object_hash: str) -> int:
    """The size of a checkpoint's file object, by one stat.

    An object the origin no longer holds is a checkpoint still arriving
    (`CheckpointIncompleteError`); an entry at its path that cannot be stat'ed,
    or is no regular file, is a file of the origin that cannot be read
    (`OriginFileUnreadableError`).
    """
    path = handle.object_path(object_hash)
    try:
        found = os.stat(path)
    except (FileNotFoundError, NotADirectoryError) as exc:
        raise CheckpointIncompleteError(
            # The refusal of a file object the origin no longer holds.
            f"the file object {object_hash} a checkpoint names cannot be read yet: it is not in the origin"
        ) from exc
    except OSError as exc:
        raise OriginFileUnreadableError(f"{path}: {exc.strerror or exc}") from exc
    if not S_ISREG(found.st_mode):
        raise OriginFileUnreadableError(f"{path}: not a regular file")
    return found.st_size


def _context_read(reading: CaptureContext, *, directories: bool = True) -> NameRead:
    """Payloads for display names, read from ``reading``'s state, each unit
    once; a directory family's only where ``directories``."""
    ids: dict[str, Any] = {}
    payloads: dict[tuple[str, str], Mapping[str, Any] | None] = {}

    def held(family: str, unit_id: str) -> Mapping[str, Any] | None:
        key = (family, unit_id)
        if key not in payloads:
            shape = SHAPE_BY_FAMILY.get(family)
            payloads[key] = (
                _workspace_payload(reading, family, unit_id, ids)
                if _scope_carries(family, reading.scope) and (directories or shape != "directory")
                else None
            )
        return payloads[key]

    def read(family: str, unit_id: str) -> Mapping[str, Any] | None:
        payload = held(family, unit_id)
        if payload is None and (pair := _paired_family(family, unit_id)) is not None:
            return held(pair, unit_id)
        return payload

    return read


def _references_json(
    family: str, content: Mapping[str, Any], read: NameRead
) -> list[dict[str, str]]:
    """The units a record's live references name, each beside its display name."""
    return [
        {"field": field, "family": referred, "id": unit_id,
         "name": display_name(referred, unit_id, read)}
        for field, referred, unit_id in unit_references(family, content, read)
    ]


def _workspace_payload(
    reading: CaptureContext, family: str, unit_id: str, ids: dict[str, Any]
) -> Mapping[str, Any] | None:
    """One unit's payload for its display name, from ``reading``'s state: a
    unit family's as it serializes it, a directory family's planned fields;
    `None` where the state holds no such unit. ``ids`` keeps each family's
    identities or plans, read once."""
    if family not in FAMILY_REGISTRY:
        return None
    serializer = family_for(family)
    shape = SHAPE_BY_FAMILY[family]
    if shape == "unit":
        if family not in ids:
            ids[family] = frozenset(serializer.unit_ids(reading))
        return dict(serializer.serialize(reading, unit_id)) if unit_id in ids[family] else None
    if shape == "directory":
        if family not in ids:
            ids[family] = {plan.unit_id: plan for plan in serializer.plans(reading)}
        plan = ids[family].get(unit_id)
        return None if plan is None else {**plan.fields, "path": plan.path}
    return None


def _bytes_content(data: bytes) -> dict[str, Any]:
    """Bytes as a unit read carries them: text where they decode as UTF-8."""
    try:
        return {"data": data.decode("utf-8"), "encoding": "utf-8"}
    except UnicodeDecodeError:
        return {"data": base64.b64encode(data).decode("ascii"), "encoding": "base64"}


def _path_content(path: Path) -> dict[str, Any]:
    """A workspace file's object hash and size, and its bytes up to the
    inspection limit, taken in one pass as a capture reads the file."""
    read = file_object_read(path, limit=_INSPECT_DATA_LIMIT)
    content: dict[str, Any] = {"object": read.object, "size": read.size}
    if read.data is not None:
        content.update(_bytes_content(read.data))
    return content


def _workspace_file(reading: CaptureContext, family: str, anchor: Any, path: str) -> Path | None:
    """Where the workspace holds a file of ``family`` at ``anchor`` and ``path``."""
    for plan in family_for(family).plans(reading):
        if plan.anchor == anchor and plan.path == path:
            return reading.paths.root / plan.source
    return None


def _workspace_file_of(
    reading: CaptureContext, family: str, pair: str | None, anchor: Any, path: str
) -> tuple[str, Path] | None:
    """The family that holds the workspace's file at ``anchor`` and ``path``,
    and where it lies: ``family``'s, else, where ``family`` holds none, the
    file of ``pair``, the other family of a note file's pair."""
    for held in (family, pair):
        if held is None:
            continue
        located = _workspace_file(reading, held, anchor, path)
        if located is not None:
            return held, located
    return None


def _workspace_directory(
    reading: CaptureContext, family: str, unit_id: str, *, member: str | None = None,
) -> dict[str, Any] | None:
    """A workspace directory unit as a checkpoint's is read: its own fields and
    each member's path, size and object hash, taken as a capture lists it."""
    serializer = family_for(family)
    plan = next((plan for plan in serializer.plans(reading) if plan.unit_id == unit_id), None)
    if plan is None:
        return None
    root = reading.paths.root / plan.source
    file_root = serializer.root_is_file(plan.fields)
    if member is not None:
        if file_root and path_kind(root) == "file" and member == root.name:
            return {"path": member, **_path_content(root)}
        if not file_root and path_kind(root) == "directory" and member in walk_files(root):
            return {"path": member, **_path_content(root / member)}
        raise NotFoundError(f"The directory {unit_id!r} has no member {member!r}.")
    members = root_members(root, file_root=file_root)
    return {
        "path": plan.path,
        "fields": dict(plan.fields),
        "members": sorted(
            ({"path": str(relative), "size": size, "object": digest}
             for relative, digest, size in members),
            key=lambda member: member["path"],
        ),
    }


def _held_file_content(
    reading: CaptureContext, handle: OriginStore | None, row: Mapping[str, Any]
) -> dict[str, Any]:
    """The size and bytes of the object a choice's file side holds: a checkpoint
    side's read from the origin, the workspace's from its file where the file
    still hashes to the object the preview holds, a paper's note file looked
    up in either note-file family as the workspace's unit read looks it up.
    Empty where neither reads: an object absent from the origin, or there and
    unreadable, answers without its size and bytes, and one there that does
    not verify refuses."""
    content = row["content"]
    held = content.get("object")
    if not is_object_hash(held):
        return {}
    if row["side"] != WORKSPACE_LABEL:
        if handle is None:
            return {}
        try:
            size = _object_size(handle, held)
        except (OSError, CheckpointIncompleteError):
            return {}
        try:
            return _sized_content(handle, held, size)
        except OSError:
            return {}
    try:
        anchor, path = anchor_from_json(content["anchor"]), str(content["path"])
        found = _workspace_file_of(
            reading, row["family"], _paired_family(row["family"], file_unit_id(anchor, path)),
            anchor, path,
        )
        if found is None:
            return {}
        read = _path_content(found[1])
    except (OSError, OpenPhysicsError):
        return {}
    return read if read["object"] == held else {}


def _directory_content(
    handle: OriginStore, context: CaptureContext, family: str, unit_id: str
) -> dict[str, Any]:
    """A directory unit as its family publishes it: its fields and members.

    The members are the ones its listing names, so a root the family carried as
    one file — an `imported_material` copy whose `root_kind` is `file` — is its
    one member under its own name, each with its object's hash and size.
    """
    payload = _directory_payload(handle, context, family, unit_id)
    listing = payload.pop("entries")
    members = sorted(
        (
            {
                "path": str(relative),
                "size": _object_size(handle, digest),
                "object": digest,
            }
            for relative, digest in listing
        ),
        key=lambda member: member["path"],
    )
    return {
        "path": str(payload[family_for(family).root_field]),
        "fields": payload,
        "members": members,
    }


def _held_directory_content(
    handle: OriginStore | None, row: Mapping[str, Any], workspace_size: Callable[[str], int | None],
) -> dict[str, Any]:
    """The preview's own listing, with sizes indexed by its object hashes."""
    fields = dict(row["content"])
    members = []
    for path, digest in sorted(fields.pop("entries")):
        member: dict[str, Any] = {"path": path, "object": digest}
        size = workspace_size(digest)
        if size is None and handle is not None:
            try:
                size = _object_size(handle, digest)
            except (OSError, CheckpointIncompleteError, OriginFileUnreadableError):
                pass
        if size is not None:
            member["size"] = size
        members.append(member)
    return {"path": fields[family_for(row["family"]).root_field], "fields": fields, "members": members}


def _directory_payload(
    handle: OriginStore, context: CaptureContext, family: str, unit_id: str
) -> dict[str, Any]:
    """Read the directory's published fields and object hashes once."""
    payload = dict(
        database.published_payloads(context, member_reader(handle), [family])
        .get(family, {})
        .get(unit_id)
        or {}
    )
    if not payload:
        raise NotFoundError(f"The checkpoint carries no {family} directory {unit_id!r}.")
    return payload


__all__ = [
    "ARRIVAL_ITEM_PREFIX",
    "DiscoveryReport",
    "SharingSurface",
    "arrival_item_id",
]
