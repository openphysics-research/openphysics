"""Push: a checkpoint prepared once, published into its origin, and recorded.

A Push is a preview and a confirmation. The preview captures the workspace into
the attempt's staging directory — the checkpoint's database, compressed, and its
file objects — builds the manifest from that capture and from the provenance the
origin draft gives, and records the attempt `previewed` with the manifest
verbatim. Nothing reaches the origin and nothing is written to the draft: a
preview that is never confirmed leaves no payload where the origin's recipients
can read it.

The captured candidate is what a confirmed Push publishes, and local edits after
the capture are later work relative to the published checkpoint. What
confirmation checks is the draft: its selected scope and the provenance it now
gives must still be the manifest's, and the staged candidate must be whole,
which confirming also makes durable. A confirmed attempt then walks the
contract's steps with its state written after each: every file object and then
the database written into the origin, each verified there, the manifest written
last. Which file objects a checkpoint needs is read from its database: the
staged copy, or the origin's where staging no longer holds it. Writing the
manifest is the irreversible boundary. Recording it — the draft adopting the new
checkpoint as its base and consuming the pending work the manifest published —
is one write transaction. Until then the attempt fences its origin's draft:
the confirmation and every draft writer check the fence inside the write
transaction they write in (`store.fenced_sharing_write`), so what step 5
records is the draft the manifest was built from.

A preview may carry a label and a message. They are no part of the checkpoint:
they wait beside the capture and are written as the checkpoint's note once its
file exists, under the Push's own collaborator name and time, and a note that
cannot be written leaves the Push as it is.

Every state is durable before the next step begins, so an interrupted attempt
resumes rather than repeats. The objects are content-addressed and the manifest
is stored verbatim, so a resumed attempt writes the same checkpoint under the
same id, and finds whatever an earlier run already wrote. An origin that stops
answering leaves the attempt in the state it reached, because whether the
publication happened cannot then be established; `publish_attempt` is the retry,
and it verifies the same publication rather than creating a second checkpoint.

The sharing contract's Publishing Push and Preview validity sections own these
rules, with Checkpoint notes for the Push's note; §`publish.py` states this
module's surface.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from ..common import utc_now
from ..errors import (
    CheckpointInvalidError,
    CheckpointUnsupportedError,
    ConflictError,
    NotFoundError,
    OpenPhysicsError,
    OriginUnavailableError,
    PublicationUnverifiedError,
    ValidationError,
)
from ..store.sharing import IN_FLIGHT_PUBLISH_STATES
from . import bookkeeping, database
from .canonical import canonical_json, is_text, require_object_hash
from .capture import build_manifest, capture
from .install import staging_root
from .origin import (
    CHECKPOINTS_DIRNAME,
    DATABASE_FILE_NAME,
    NOTES_DIRNAME,
    OBJECTS_DIRNAME,
    checkpoint_id_for,
    fsync_directories,
    make_durable,
    manifest_bytes,
    manifest_from_json,
    manifest_to_json,
)
from .types import (
    NO_PROGRESS,
    OBJECTS_PER_REPORT,
    CaptureContext,
    Checkpoint,
    OriginIdentity,
    Progress,
    PublishAttempt,
    PublishState,
    ScopeKey,
    report_count,
)

if TYPE_CHECKING:  # pragma: no cover - typing only
    from ..project import ProjectPaths as Paths
    from ..store import OpenPhysicsStore as Store
    from .origin import OriginStore


#: The store mints attempt ids `push-<hex>`, and an attempt's staging directory,
#: under the staging area installs share, is named for its id. A capture still
#: in progress has no attempt yet, so its directory carries this longer prefix
#: until the attempt it becomes is recorded. The prefix is Push's alone.
_ATTEMPT_PREFIX = "push-"
_CAPTURE_PREFIX = f"{_ATTEMPT_PREFIX}capture-"

#: The label and message a preview carried, beside the attempt's staged objects
#: until step 4 writes them as the checkpoint's note.
_NOTE_FILE = "note.json"


# --- the preview ----------------------------------------------------------


def prepare_push(
    store: Store,
    paths: Paths,
    origin: OriginStore,
    *,
    collaborator_name: str,
    scope: Sequence[ScopeKey],
    label: str | None = None,
    message: str | None = None,
    progress: Progress = NO_PROGRESS,
) -> PublishAttempt:
    """Capture the workspace and record the Push it would publish, `previewed`.

    ``scope`` is the attempt's, carried by its manifest, and a key outside the
    origin's audience ceiling is refused. Confirmation compares it with the
    draft's selected scope. The capture lands in the attempt's staging
    directory; nothing is written into the origin or the draft. A ``label`` or
    ``message``, stripped and not empty, waits beside it until the checkpoint
    file exists, and is then written as the checkpoint's note. Reports
    `capturing`, then `building`.
    """
    name = str(collaborator_name).strip()
    if not name:
        raise ValidationError("A Push names the collaborator it is pushed under.")
    note = _note_fields(label=label, message=message)
    identity = origin.identity()
    origin_id = identity.origin_id
    keys = _push_scope(identity, scope)
    provenance = bookkeeping.provenance_for_push(store, origin_id, scope=keys)

    capture_dir = staging_root(paths) / f"{_CAPTURE_PREFIX}{uuid4().hex[:16]}"
    try:
        snapshot = capture(
            CaptureContext(store=store, paths=paths, scope=keys, origin_id=origin_id),
            capture_dir,
            progress=progress,
        )
        if note:
            capture_dir.mkdir(parents=True, exist_ok=True)
            (capture_dir / _NOTE_FILE).write_bytes(canonical_json(note))
        manifest = build_manifest(
            snapshot,
            origin_id=origin_id,
            collaborator_name=name,
            created_at=utc_now(),
            scope=keys,
            provenance=provenance,
        )
        row = store.create_sharing_publish_attempt(
            origin_id,
            checkpoint_id=checkpoint_id_for(manifest),
            manifest_json=manifest_bytes(manifest).decode("utf-8"),
        )
    except BaseException:
        shutil.rmtree(capture_dir, ignore_errors=True)
        raise
    if capture_dir.exists():
        os.replace(capture_dir, _staging_directory(paths, row["attempt_id"]))
    return _attempt_from_row(row)


def _note_fields(*, label: str | None, message: str | None) -> dict[str, str]:
    """The preview's label and message that the note will carry: each given
    one, stripped, where it is not empty."""
    fields: dict[str, str] = {}
    for field_name, value in (("label", label), ("message", message)):
        if value is None:
            continue
        if not is_text(value):
            raise ValidationError(f"A Push's {field_name} must be text that encodes as UTF-8.")
        if value.strip():
            fields[field_name] = value.strip()
    return fields


def _push_scope(
    identity: OriginIdentity, scope: Sequence[ScopeKey]
) -> tuple[ScopeKey, ...]:
    """The attempt's scope: sorted, deduplicated, and inside the ceiling."""
    keys = sorted({str(key).strip() for key in scope if str(key).strip()})
    ceiling = set(bookkeeping.scope_ceiling(identity.audience))
    refused = [key for key in keys if key not in ceiling]
    if refused:
        raise ValidationError(
            f"scope key(s) outside this origin's ceiling: {refused}"
        )
    return tuple(keys)  # type: ignore[return-value]


# --- confirmation and the published steps ---------------------------------


def publish_attempt(
    store: Store,
    paths: Paths,
    origin: OriginStore,
    attempt_id: str,
    *,
    progress: Progress = NO_PROGRESS,
) -> Checkpoint:
    """Confirm a `previewed` attempt, then take it from its state to `recorded`.

    This is also the retry of an attempt an unreachable origin left unverified.
    An attempt already `recorded` returns its checkpoint and writes nothing. One
    `abandoned` is refused: a fresh preview prepares another. Reports each step
    by its stage from the one the attempt resumes at: `confirming`,
    `writing_objects`, `verifying`, `writing_checkpoint`, `recording`.
    """
    attempt = _read_attempt(store, attempt_id)
    if attempt.state == "abandoned":
        raise ConflictError(
            f"Push attempt {attempt_id} was abandoned; preview the Push again."
        )
    if attempt.state in ("previewed", "prepared", "objects_written"):
        _require_origin(store, origin, attempt)
    resumed = attempt.state != "previewed"
    if not resumed:
        attempt = _confirm(store, paths, origin, attempt, progress)
    _resume(store, paths, origin, attempt, resumed=resumed, progress=progress)
    return Checkpoint(checkpoint_id=attempt.checkpoint_id, manifest=attempt.manifest)


def abandon_attempt(store: Store, attempt_id: str) -> None:
    """Abandon an attempt that has not published its checkpoint.

    Publication is the irreversible boundary: a published checkpoint stays in the
    append-only origin, and publishing the attempt records it. An attempt in
    `objects_written` may have written its manifest before the state that says
    so, so its origin is asked first; an origin that cannot answer keeps the
    attempt for verification.
    """
    attempt = _read_attempt(store, attempt_id)
    if attempt.state == "abandoned":
        return
    if attempt.state in ("published", "recorded") or (
        attempt.state == "objects_written" and _checkpoint_written(store, attempt)
    ):
        raise ConflictError(
            f"Push attempt {attempt.attempt_id} pushed checkpoint "
            f"{attempt.checkpoint_id[:12]}, which stays in its origin; retrying "
            "the Push records it."
        )
    _abandon(store, store.paths, attempt, detail="abandoned before it was pushed")


def recover_push(
    store: Store, paths: Paths, origin: OriginStore, *, progress: Progress = NO_PROGRESS
) -> tuple[PublishAttempt, ...]:
    """The daemon-start recovery of Push, returning the attempts it acted on.

    Every `previewed` attempt, of whichever origin, is abandoned: a preview is
    never resumed, and only a confirmed Push reaches the irreversible boundary.
    Every `published` attempt, of whichever origin, is recorded: its checkpoint
    is already in its origin, and step 5 is local. The given origin's attempts in
    `prepared` or `objects_written` resume at step 2; one whose origin stops
    answering keeps its state, its `detail` saying why, and a `prepared` one
    whose staged candidate is damaged is abandoned. An origin whose identity
    cannot be read raises `OriginUnavailableError`, and its unpublished attempts
    wait for it. Retrying an attempt at any other time is `publish_attempt`.
    The steps taken for the given origin's attempts are reported to
    ``progress``.
    """
    own = _own_origin_id(store, origin)
    acted: list[PublishAttempt] = []
    for row in store.list_sharing_publish_attempts(states=["previewed"]):
        acted.append(
            _abandon(
                store,
                paths,
                _attempt_from_row(row),
                detail="abandoned at recovery: a preview is never resumed",
            )
        )
    for row in store.list_sharing_publish_attempts(states=["published"]):
        published = _attempt_from_row(row)
        if published.origin_id == own:
            progress.stage("recording")
        acted.append(_record(store, paths, published))
    _sweep_staging(store, paths)
    origin_id = origin.identity().origin_id
    for row in store.list_sharing_publish_attempts(
        origin_id=origin_id, states=["prepared", "objects_written"]
    ):
        attempt = _attempt_from_row(row)
        try:
            _resume(store, paths, origin, attempt, resumed=True, progress=progress)
        except (PublicationUnverifiedError, ConflictError):
            pass
        acted.append(_read_attempt(store, attempt.attempt_id))
    return tuple(acted)


def _confirm(
    store: Store,
    paths: Paths,
    origin: OriginStore,
    attempt: PublishAttempt,
    progress: Progress,
) -> PublishAttempt:
    """Step 1: the draft the preview was built from must still hold.

    The staged objects are the candidate itself: each the origin does not
    already hold whole is read against its name and made durable first, outside
    any transaction. Then, in one write transaction under the origin's fence,
    the draft is compared and the attempt moved to `prepared`: its selected
    scope must be the manifest's, and the
    provenance it gives under that scope must be the manifest's, which covers
    its base and every pending source with its dispositions. No draft write and
    no other confirmation lands between the comparison and `prepared`, and the
    fence refuses while another attempt of the origin is in flight, leaving
    this one `previewed`.
    """
    progress.stage("confirming")
    manifest = attempt.manifest
    damaged = _stage_durably(paths, origin, attempt, progress)
    moved: list[str] = []
    with store.fenced_sharing_write(attempt.origin_id):
        if bookkeeping.read_draft(store, attempt.origin_id).scope != manifest.scope:
            moved.append(
                "the scope selected for this origin's next Push is not the preview's"
            )
        provenance = bookkeeping.provenance_for_push(
            store, attempt.origin_id, scope=manifest.scope
        )
        if (
            manifest_to_json(replace(manifest, provenance=tuple(provenance)))[
                "provenance"
            ]
            != manifest_to_json(manifest)["provenance"]
        ):
            moved.append("this origin's base or pending sources changed")
        if damaged is not None:
            moved.append(f"the staged copy of {damaged} is missing or torn")
        if not moved:
            store.set_sharing_publish_attempt_state(attempt.attempt_id, "prepared")
    if moved:
        reason = "; ".join(moved)
        _abandon(store, paths, attempt, detail=f"refused at confirmation: {reason}")
        raise ConflictError(
            f"The Push preview {attempt.attempt_id} no longer holds: {reason}. "
            "Preview the Push again."
        )
    return replace(attempt, state="prepared")


def _resume(
    store: Store,
    paths: Paths,
    origin: OriginStore,
    attempt: PublishAttempt,
    *,
    resumed: bool,
    progress: Progress,
) -> PublishAttempt:
    """Steps 2 to 5, from wherever a confirmed attempt stands; ``resumed`` when
    an earlier run confirmed it."""
    if attempt.state in ("prepared", "objects_written"):
        written = _write_objects(
            store, paths, origin, attempt, resumed=resumed, progress=progress
        )
        attempt = _advance(store, attempt, "objects_written")
        _verify_objects(store, origin, attempt, written, progress)
        progress.stage("writing_checkpoint")
        with _against_origin(store, attempt, "writing the checkpoint"):
            origin.write_checkpoint(attempt.manifest, owner=attempt.attempt_id)
        _write_note(paths, origin, attempt)
        attempt = _advance(store, attempt, "published")
    if attempt.state == "published":
        progress.stage("recording")
        attempt = _record(store, paths, attempt)
    return attempt


def _write_objects(
    store: Store,
    paths: Paths,
    origin: OriginStore,
    attempt: PublishAttempt,
    *,
    resumed: bool,
    progress: Progress,
) -> tuple[str, ...]:
    """Step 2: every file object the checkpoint needs, then its database, into
    the origin.

    The file objects are those the checkpoint's database names, read from the
    staged database or, once the origin holds the database, from the origin's.
    An object the origin already holds whole is left as it is, so a resumed
    attempt rewrites nothing; the rest stream from staging into
    `write_objects`, one object's bytes read at a time, their copies made
    durable in batches and each directory once (sharing.md § Write order). Then
    the database is copied into `checkpoints/<checkpoint_id>/`, where the origin
    does not already hold it whole. Each copy is named for its file and this
    attempt, so a resumed attempt first removes the copies an interrupted run
    left beside the files it needs. Every run, resumed or not, then fsyncs,
    once each, the directories holding the objects the origin already held and
    every directory in which an earlier run, of this attempt or of one
    abandoned since, may have made an entry, each where it stands.

    A file under an object's or the database's name that does not verify is not
    it, and it is written over. Before `objects_written` a staged copy that is
    missing or torn leaves the attempt nothing to publish, and it is abandoned;
    its manifest cannot have been written, since that follows
    `objects_written`. From `objects_written` on, every file reached the origin
    once: one lost there since is written again from staging where staging
    still holds it, and step 3 reports it otherwise.

    Counts the files written of those the origin lacks, the database among
    them, once per batch the writer places. Returns the objects the checkpoint
    needs.
    """
    progress.stage("writing_objects")
    manifest = attempt.manifest
    required = _required(store, paths, origin, attempt)
    with _against_origin(store, attempt, "writing objects"):
        if resumed:
            origin.remove_temporaries(
                required, owner=attempt.attempt_id, checkpoint_id=attempt.checkpoint_id
            )
        absent = [name for name in required if not origin.verify_object_bytes(name)]
        database_absent = not origin.verify_database_bytes(
            attempt.checkpoint_id, manifest.database
        )
        missed = set(absent)
        fsync_directories(
            origin.object_path(name).parent for name in required if name not in missed
        )
        _fsync_entered(origin, attempt)
    missing: list[str] = []
    total = len(absent) + (1 if database_absent else 0)
    written = reported = 0
    progress.stage("writing_objects", done=0, total=total)

    def staged() -> Iterator[bytes]:
        nonlocal written, reported
        for name in absent:
            payload = _read_staged(paths, attempt, name)
            if payload is not None:
                yield payload
                # The bytes go before the next copy is read.
                del payload
                # The writer asks for the next payload only once it has taken
                # this one, and placed its batch where this one filled it; the
                # last batch is placed once the payloads run out, below.
                written += 1
                if written % OBJECTS_PER_REPORT == 0:
                    progress.stage("writing_objects", done=written, total=total)
                    reported = written
            elif attempt.state != "objects_written":
                missing.append(f"object {name}")
                return

    with _against_origin(store, attempt, "writing objects"):
        origin.write_objects(staged(), owner=attempt.attempt_id)
    if not missing and database_absent:
        source = _staged_database(paths, attempt)
        if _staged_verifies(source, manifest.database.hash):
            with _against_origin(store, attempt, "writing the database"):
                origin.write_database(
                    attempt.checkpoint_id,
                    source,
                    manifest.database,
                    owner=attempt.attempt_id,
                )
            written += 1
        elif attempt.state != "objects_written":
            missing.append("the database")
    if written != reported:
        progress.stage("writing_objects", done=written, total=total)
    if missing:
        (what,) = missing
        _abandon(
            store,
            paths,
            attempt,
            detail=(
                f"abandoned: the staged copy of {what} is missing or torn, "
                "and the origin does not hold it"
            ),
        )
        raise ConflictError(
            f"Push attempt {attempt.attempt_id} cannot finish: the staged copy of "
            f"{what} is missing or torn, and its origin does not hold it "
            "whole. The attempt is abandoned; preview the Push again."
        )
    return tuple(required)


def _fsync_entered(origin: OriginStore, attempt: PublishAttempt) -> None:
    """Fsync, once each and each where it stands, `objects/`, the checkpoint's
    directory, `checkpoints/`, `notes/` and the origin's folder: every directory
    of the origin in which an earlier run, of this attempt or of one abandoned
    since, may have made an entry. A `notes/` that cannot be opened is passed
    over (sharing.md § Publishing Push)."""
    root = origin.root
    fsync_directories(
        directory
        for directory in (
            root / OBJECTS_DIRNAME,
            origin.database_path(attempt.checkpoint_id).parent,
            root / CHECKPOINTS_DIRNAME,
        )
        if directory.is_dir()
    )
    notes = root / NOTES_DIRNAME
    try:
        if notes.is_dir():
            fsync_directories([notes])
    except OSError:
        pass
    fsync_directories([root])


def _verify_objects(
    store: Store,
    origin: OriginStore,
    attempt: PublishAttempt,
    required: Sequence[str],
    progress: Progress,
) -> None:
    """Step 3: every object and the database resolve in the origin and hash to
    their names, their bytes read (ruling R40)."""
    total = len(required) + 1
    progress.stage("verifying", done=0, total=total)
    unverified: list[str] = []
    for done, name in enumerate(required, 1):
        if not origin.verify_object_bytes(name):
            unverified.append(name)
        report_count(progress, "verifying", done, total, every=OBJECTS_PER_REPORT)
    if not origin.verify_database_bytes(attempt.checkpoint_id, attempt.manifest.database):
        unverified.append(f"the database {attempt.manifest.database.hash}")
    report_count(progress, "verifying", total, total, every=OBJECTS_PER_REPORT)
    if unverified:
        note = (
            f"{len(unverified)} object(s) do not verify in the origin at "
            f"{origin.root}, first {unverified[0]}"
        )
        _advance(store, attempt, attempt.state, detail=note)
        raise PublicationUnverifiedError(
            f"Push attempt {attempt.attempt_id}: {note}. The attempt keeps its "
            "state; a retry verifies the same Push."
        )


def _write_note(paths: Paths, origin: OriginStore, attempt: PublishAttempt) -> None:
    """The label and message the preview carried, as the checkpoint's note.

    Written once the checkpoint file exists, each field set by the manifest's
    collaborator name at its `created_at`, so a field whose time is later
    changed after the Push. A checkpoint that already has a note file keeps it:
    a resumed attempt whose earlier run wrote the note, or a note edited since,
    stays as it stands. The note is no part of the attempt's verification or
    state, so one that cannot be written leaves the Push as it is.
    """
    try:
        staged = json.loads(
            (_staging_directory(paths, attempt.attempt_id) / _NOTE_FILE).read_bytes()
        )
    except (OSError, ValueError):
        return
    if not isinstance(staged, dict):
        return
    fields = {
        key: value
        for key, value in staged.items()
        if key in ("label", "message") and isinstance(value, str)
    }
    if not fields:
        return
    manifest = attempt.manifest
    try:
        if origin.note_path(attempt.checkpoint_id).exists():
            return
        origin.set_note(
            attempt.checkpoint_id,
            collaborator_name=manifest.collaborator_name,
            at=manifest.created_at,
            owner=attempt.attempt_id,
            **fields,
        )
    except (OSError, OpenPhysicsError):
        return


def _record(store: Store, paths: Paths, attempt: PublishAttempt) -> PublishAttempt:
    """Step 5: the draft adopts the checkpoint and consumes what it published.

    The origin's other previews are abandoned in the same transaction: the
    provenance the draft now gives names the checkpoint as its base, which none
    of theirs does, so none could be confirmed. Their staging goes with the
    attempt's own once the transaction commits.
    """
    manifest = attempt.manifest
    with store.atomic_write_batch():
        bookkeeping.consume_publication(
            store,
            attempt.origin_id,
            attempt.checkpoint_id,
            provenance=manifest.provenance,
            scope=manifest.scope,
        )
        store.set_sharing_publish_attempt_state(attempt.attempt_id, "recorded")
        superseded = [
            str(row["attempt_id"])
            for row in store.list_sharing_publish_attempts(
                origin_id=attempt.origin_id, states=["previewed"]
            )
        ]
        for attempt_id in superseded:
            store.set_sharing_publish_attempt_state(
                attempt_id,
                "abandoned",
                detail=(
                    f"abandoned when Push attempt {attempt.attempt_id} recorded "
                    f"checkpoint {attempt.checkpoint_id[:12]} as this origin's base"
                ),
            )
    for attempt_id in (attempt.attempt_id, *superseded):
        shutil.rmtree(_staging_directory(paths, attempt_id), ignore_errors=True)
    return replace(attempt, state="recorded")


# --- the origin -----------------------------------------------------------


def _own_origin_id(store: Store, origin: OriginStore) -> str | None:
    """The attached origin whose bound folder the handle reads, or None.

    Recovery records every `published` attempt, of whichever origin, before it
    needs the folder; the handle's own are reported under its progress, read
    from the store's folder binding, so whether the folder answers does not
    matter.
    """
    bound = {
        str(row["origin_id"])
        for row in store.list_sharing_origins()
        if row.get("folder_path") and Path(str(row["folder_path"])) == origin.root
    }
    return bound.pop() if len(bound) == 1 else None


def _require_origin(
    store: Store, origin: OriginStore, attempt: PublishAttempt
) -> None:
    """The handle must be the origin the attempt's manifest names."""
    with _against_origin(store, attempt, "reading the origin's identity"):
        identity = origin.identity()
    if identity.origin_id != attempt.origin_id:
        raise ValidationError(
            f"Push attempt {attempt.attempt_id} pushes to {attempt.origin_id}; "
            f"the folder at {origin.root} holds {identity.origin_id}."
        )


@contextmanager
def _against_origin(
    store: Store, attempt: PublishAttempt, doing: str
) -> Iterator[None]:
    """Translate an origin that stopped answering into an unverified outcome.

    Wraps origin calls only. The attempt keeps the state it reached, and its
    `detail` records what was being done, so the next run knows to verify
    rather than to start again.
    """
    try:
        yield
    except (OriginUnavailableError, OSError) as exc:
        note = f"the origin could not be reached while {doing}: {exc}"
        _advance(store, attempt, attempt.state, detail=note)
        raise PublicationUnverifiedError(
            f"Push attempt {attempt.attempt_id}: {note}. The attempt keeps its "
            "state; a retry verifies the same Push."
        ) from exc


def _checkpoint_written(store: Store, attempt: PublishAttempt) -> bool:
    """Whether the attempt's manifest is already in its origin."""
    with _against_origin(store, attempt, "checking for its checkpoint"):
        origin = bookkeeping.open_origin(store, attempt.origin_id)
        return attempt.checkpoint_id in origin.list_checkpoint_ids()


# --- staged objects -------------------------------------------------------


def _staging_directory(paths: Paths, attempt_id: str) -> Path:
    return staging_root(paths) / attempt_id


def _staged_path(paths: Paths, attempt_id: str, name: str) -> Path:
    name = require_object_hash(name)
    return _staging_directory(paths, attempt_id) / OBJECTS_DIRNAME / name[:2] / name


def _read_staged(paths: Paths, attempt: PublishAttempt, name: str) -> bytes | None:
    """An object's staged bytes, or None when the copy is missing or torn."""
    try:
        payload = _staged_path(paths, attempt.attempt_id, name).read_bytes()
    except OSError:
        return None
    return payload if hashlib.sha256(payload).hexdigest() == name else None


def _stage_durably(
    paths: Paths, origin: OriginStore, attempt: PublishAttempt, progress: Progress
) -> str | None:
    """Check each staged file the origin lacks against its hash and make it
    durable: the database, and each file object it names; and the staged note
    with them, where the attempt has one.

    A file the origin already holds whole needs no staged copy: step 2 leaves it
    as it is. Returns what is missing or torn in staging — the database, or the
    first object — or None once every copy step 2 will need, and the
    directories holding them up to the one holding `staging/`, are durable
    (sharing.md § Write order). Counts the
    files checked of those the checkpoint names, the database among them.
    """
    manifest = attempt.manifest
    staging = _staging_directory(paths, attempt.attempt_id)
    source = _staged_database(paths, attempt)
    names = _database_objects(paths, origin, attempt)
    if names is None:
        return f"the database {manifest.database.hash}"
    checked = list(names)
    total = len(checked) + 1
    progress.stage("confirming", done=0, total=total)
    needed: list[Path] = []
    if not origin.verify_database_bytes(attempt.checkpoint_id, manifest.database):
        if not _staged_verifies(source, manifest.database.hash):
            return f"the database {manifest.database.hash}"
        needed.append(source)
    report_count(progress, "confirming", 1, total, every=OBJECTS_PER_REPORT)
    for done, name in enumerate(checked, 2):
        if not origin.verify_object_bytes(name):
            if _read_staged(paths, attempt, name) is None:
                return f"object {name}"
            needed.append(_staged_path(paths, attempt.attempt_id, name))
        report_count(progress, "confirming", done, total, every=OBJECTS_PER_REPORT)
    note = staging / _NOTE_FILE
    if note.is_file():
        needed.append(note)
    make_durable(needed)
    fsync_directories(
        directory
        for directory in (
            *sorted({path.parent for path in needed}),
            staging / OBJECTS_DIRNAME,
            staging,
            staging_root(paths),
            staging_root(paths).parent,
        )
        if directory.is_dir()
    )
    return None


def _abandon(
    store: Store, paths: Paths, attempt: PublishAttempt, *, detail: str
) -> PublishAttempt:
    """Abandon the attempt and remove its staging; one that reached `prepared`
    first has the temporary copies its steps 2 and 4 left in its origin
    removed, so a stop before the state is written leaves the attempt as it
    was."""
    if attempt.state in ("prepared", "objects_written"):
        _remove_temporaries(store, paths, attempt)
    abandoned = _advance(store, attempt, "abandoned", detail=detail)
    shutil.rmtree(_staging_directory(paths, attempt.attempt_id), ignore_errors=True)
    return abandoned


def _remove_temporaries(store: Store, paths: Paths, attempt: PublishAttempt) -> None:
    """The temporary copies a process stopped inside the attempt's step 2 or 4
    left beside the files it needs, in the checkpoint's directory and in
    `notes/`, named for the attempt (sharing.md § Write order), removed where
    the origin answers: an abandonment does not wait on its origin."""
    try:
        handle = bookkeeping.open_origin(store, attempt.origin_id)
        names = _database_objects(paths, handle, attempt) or ()
        handle.remove_temporaries(
            names, owner=attempt.attempt_id, checkpoint_id=attempt.checkpoint_id
        )
    except (OriginUnavailableError, OSError):
        return


def _sweep_staging(store: Store, paths: Paths) -> None:
    """Remove every Push staging directory no in-flight attempt still needs.

    What is left behind is a capture that stopped before its attempt was
    recorded, or the staging of an attempt that finished or was abandoned before
    its directory went.
    """
    root = staging_root(paths)
    if not root.is_dir():
        return
    needed = {
        row["attempt_id"]
        for row in store.list_sharing_publish_attempts(
            states=list(IN_FLIGHT_PUBLISH_STATES)
        )
    }
    for entry in root.iterdir():
        if (
            entry.name.startswith(_ATTEMPT_PREFIX)
            and entry.name not in needed
            and entry.is_dir()
        ):
            shutil.rmtree(entry, ignore_errors=True)


# --- the checkpoint's database and the objects it names -------------------


def _staged_database(paths: Paths, attempt: PublishAttempt) -> Path:
    return staged_database_path(paths, attempt.attempt_id)


def staged_database_path(paths: Paths, attempt_id: str) -> Path:
    """Where an attempt's compressed database lies in its staging."""
    return _staging_directory(paths, attempt_id) / DATABASE_FILE_NAME


def _staged_verifies(source: Path, database_hash: str) -> bool:
    """Whether the staged database's bytes hash to the manifest's."""
    try:
        with open(source, "rb") as handle:
            return hashlib.file_digest(handle, "sha256").hexdigest() == database_hash
    except OSError:
        return False


def _required(
    store: Store, paths: Paths, origin: OriginStore, attempt: PublishAttempt
) -> list[str]:
    """The file objects the checkpoint needs; an attempt whose database neither
    staging nor its origin can give has none it can name, and step 3 reports
    the database."""
    with _against_origin(store, attempt, "reading the checkpoint's database"):
        return list(_database_objects(paths, origin, attempt) or ())


def _database_objects(
    paths: Paths, origin: OriginStore, attempt: PublishAttempt
) -> tuple[str, ...] | None:
    """The file objects the attempt's checkpoint database names.

    Read from the staged database where it hashes to the manifest's, and
    otherwise from the origin's copy where the origin holds it whole, each
    decompressed into a scratch file in the attempt's staging that is removed
    after; ``None`` where neither can be read.
    """
    database_record = attempt.manifest.database
    staging = _staging_directory(paths, attempt.attempt_id)
    staging.mkdir(parents=True, exist_ok=True)
    scratch = staging / f".objects-{uuid4().hex[:16]}.db"
    try:
        source = _staged_database(paths, attempt)
        read = False
        if source.is_file():
            digest, fault = database.unpack(source, scratch, database_record.raw_size)
            read = digest == database_record.hash and fault is None
        if not read:
            try:
                copied = origin.copy_database(
                    attempt.checkpoint_id, database_record, scratch, remembered=False
                )
            except (NotFoundError, OriginUnavailableError, OSError):
                return None
            if not copied.verified or copied.fault is not None:
                return None
        conn = sqlite3.connect(f"{scratch.resolve().as_uri()}?mode=ro", uri=True)
        try:
            return database.needed_objects(conn)
        except (sqlite3.Error, CheckpointInvalidError, CheckpointUnsupportedError) as exc:
            raise ValidationError(
                f"the checkpoint's database names its files wrongly: {exc}"
            ) from exc
        finally:
            conn.close()
    finally:
        scratch.unlink(missing_ok=True)


# --- attempts -------------------------------------------------------------


def _read_attempt(store: Store, attempt_id: str) -> PublishAttempt:
    row = store.get_sharing_publish_attempt(attempt_id)
    if row is None:
        raise NotFoundError(f"Push attempt not found: {attempt_id}")
    return _attempt_from_row(row)


def _attempt_from_row(row: dict[str, Any]) -> PublishAttempt:
    return PublishAttempt(
        attempt_id=str(row["attempt_id"]),
        origin_id=str(row["origin_id"]),
        checkpoint_id=str(row["checkpoint_id"]),
        manifest=manifest_from_json(json.loads(row["manifest_json"])),
        state=row["state"],
        detail=str(row.get("detail") or ""),
    )


def _advance(
    store: Store,
    attempt: PublishAttempt,
    state: PublishState,
    *,
    detail: str | None = None,
) -> PublishAttempt:
    """Write the attempt's state, and a note where there is one, durably."""
    store.set_sharing_publish_attempt_state(attempt.attempt_id, state, detail=detail)
    return replace(
        attempt, state=state, detail=attempt.detail if detail is None else detail
    )


__all__ = [
    "abandon_attempt",
    "prepare_push",
    "publish_attempt",
    "recover_push",
    "staged_database_path",
]
