"""A checkpoint's database, copied locally for reading and comparison.

A checkpoint's data is a database of its own, which the origin holds compressed.
To inspect one or to Diff against it, the receiving side makes a
materialization: the database copied out of the origin, every byte hashed
against the manifest's `database.hash` as it is read, decompressed, checked to
be well-formed, converted to this installation's schema where it is older, and
every row read through the family readers and their field checks; and its own
`config.json` carrying the settings leaves the manifest holds. Both sides of a
Diff are then read through one interface. A materialization holds nothing else:
a checkpoint's file bytes are read from the origin's objects by the hashes its
database names.

The materialization is a disposable cache, with no journal and no install
marker. Two processes can build one checkpoint at once — the daemon and the MCP
server both materialize — so a build never writes where a reader looks: it fills a
directory of its own beside the checkpoint's, then renames it into place whole,
and each source generation's directory, whenever it exists, is a finished
materialization. Source generations use separate paths so changing the origin's
database never displaces a leased older reader. `state.json` binds that build to
the containing origin and the manifest/database file versions it read, and to
the reader's rules it was read under (`READER_RULES`), says it is finished and
whether it is worth reusing. A build and a finished materialization alike are held under a lease,
their directory's modification time: a build renews it as it works, and a reuse
or a reader's connection renews it too. Eight finished materializations are kept
per origin, the least recently used evicted first once its lease has lapsed, so
nothing in use is removed.

The sharing contract's Reading a checkpoint, `materialize.py` and
Materialization cache sections own these rules.
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import time
import uuid
from collections.abc import Callable, Mapping
from contextlib import closing
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from ..common import utc_now
from ..errors import (
    CheckpointIncompleteError,
    CheckpointInvalidError,
    CheckpointUnsupportedError,
    ConflictError,
    MaterializationEvictedError,
    NotFoundError,
    ValidationError,
)
from ..project import ProjectPaths
from ..store import SCHEMA_VERSION, OpenPhysicsStore
from ..store.flag_state import flag_reason_sql, own_flag_sql
from . import READER_RULES, SHARING_FORMAT_VERSION, database, families
from .canonical import canonical_json, is_object_hash, object_hash
from .discovery import classify_checkpoint
from .families import SCOPE_KEY_BY_FAMILY, SETTINGS_FAMILIES, family_for
from .origin import OriginStore, is_origin_id
from .types import (
    NO_PROGRESS,
    CaptureContext,
    Checkpoint,
    Materialization,
    Progress,
    ProgressStage,
)


#: The materialization cache, under the project's own `.openphysics/sharing/`.
CACHE_DIRNAME = "cache"

#: What one materialization directory holds: its database, the `config.json`
#: beside it (`database.CONFIG_FILE_NAME`), and its state.
DATABASE_NAME = database.DatabaseDirectoryPaths.DATABASE_NAME
STATE_FILE_NAME = "state.json"

#: A build in progress, beside the directory it becomes:
#: `.build-<checkpoint id>-<hex>`.
BUILD_PREFIX = ".build-"

#: A directory eviction has moved aside and is deleting: `.evict-<hex>`.
EVICT_PREFIX = ".evict-"

#: How much of the source-key hash names a generation; state checks the full key.
_SOURCE_KEY_HASH_LENGTH = 16

#: The token a build writes into its own directory, by which it knows the
#: directory is still its own.
OWNER_FILE_NAME = ".owner"

#: A directory unrenewed this long is no longer in use, and eviction may remove
#: it (sharing.md §"Materialization cache and staging").
_LEASE_SECONDS = 600

#: How often a build or a reader renews the lease it holds.
_LEASE_RENEW_SECONDS = 30

#: How many times a finished build tries to take the checkpoint's directory.
_PLACE_ATTEMPTS = 3


def materialization_root(
    paths: ProjectPaths, origin_id: str, checkpoint_id: str, *,
    source_key: tuple[Any, ...],
) -> Path:
    """A source generation's cache path; its state checks the full source key."""
    if not is_origin_id(origin_id):
        raise ValidationError(f"not an origin id: {origin_id!r}")
    if not is_object_hash(checkpoint_id):
        raise ValidationError(f"not a checkpoint id: {checkpoint_id!r}")
    generation = object_hash(canonical_json(source_key))[:_SOURCE_KEY_HASH_LENGTH]
    return (
        paths.openphysics_dir
        / "sharing"
        / CACHE_DIRNAME
        / origin_id
        / f"{checkpoint_id}.{generation}"
    )


def materialization_paths(root: Path) -> ProjectPaths:
    """The `ProjectPaths` a materialization at ``root`` is read through: its
    database and its `config.json`, in its own directory."""
    return database.DatabaseDirectoryPaths(Path(root))


def cached_concern_evidence(
    paths: ProjectPaths, origin: str, checkpoint: str, *, uid: str,
    previous_event: str, new_event: str, judgment_id: str | None,
) -> bool:
    """Prove that a cached install carried the earlier concern and no new verdict."""
    if not is_origin_id(origin) or not is_object_hash(checkpoint):
        return False
    directory = paths.openphysics_dir / "sharing" / CACHE_DIRNAME / origin
    try:
        roots = [
            root for root in directory.glob(f"{checkpoint}.*")
            if _cache_name(root.name) and _finished(root)
        ]
        if len(roots) != 1:
            return False
        root = roots[0]
        state = _read_state(root)
        if (
            state is None or state.get("database_modified") is not False
            or state.get("origin") != origin or state.get("checkpoint") != checkpoint
        ):
            return False
        with closing(sqlite3.connect(
            (root / DATABASE_NAME).as_uri() + "?mode=ro", uri=True, timeout=0.25,
        )) as conn:
            return bool(conn.execute(
                f"""
                SELECT EXISTS (
                    SELECT 1 FROM flag_history f JOIN nodes n ON n.node_id = f.node_id
                    WHERE n.uid = ? AND {own_flag_sql('n')} AND {flag_reason_sql('n')} = f.reason
                      AND f.uid = ? AND f.action = 'flagged'
                ) AND NOT EXISTS (SELECT 1 FROM flag_history WHERE uid = ?)
                  AND NOT EXISTS (SELECT 1 FROM node_review_judgments WHERE judgment_id = ?)
                """,
                (uid, previous_event, new_event, judgment_id),
            ).fetchone()[0])
    except (OSError, sqlite3.Error):
        return False


def materialization_store(root: Path) -> OpenPhysicsStore:
    """The store a finished materialization at ``root`` is read through.

    Every connection it opens renews the materialization's lease, so eviction
    leaves it in place while it is read; one evicted all the same answers
    `MaterializationEvictedError` rather than an uninitialized project.
    """
    return _MaterializationStore(Path(root))


class _MaterializationStore(OpenPhysicsStore):
    """A store over a finished materialization, each connection holding its lease."""

    def __init__(self, root: Path) -> None:
        super().__init__(materialization_paths(root))
        self._materialization_root = root
        self._lease = _Lease(root)

    def _require_initialized(self) -> None:
        self._hold_materialization()
        super()._require_initialized()

    def _connect(self, **options: Any) -> sqlite3.Connection:
        self._hold_materialization()
        return super()._connect(**options)

    def _hold_materialization(self) -> None:
        try:
            if not (self._materialization_root / DATABASE_NAME).is_file():
                raise FileNotFoundError(self._materialization_root / DATABASE_NAME)
            self._lease.renew()
        except FileNotFoundError as exc:
            raise MaterializationEvictedError(
                f"the materialization at {self._materialization_root} was evicted "
                "while it was read; materialize its checkpoint again"
            ) from exc


def materialize(
    origin: OriginStore,
    checkpoint_id: str,
    paths: ProjectPaths,
    *,
    progress: Progress = NO_PROGRESS,
) -> Materialization:
    """Build, or reuse, the materialization of one complete checkpoint.

    Reports `materializing`, naming the checkpoint, whether it builds or reuses.
    A local failure from the classification's answer until the copy is placed
    — the cache that cannot be written, the copy that cannot be opened, the
    stamp of a reuse — is local work (`database.local_work`) in the origin's
    cache directory, and its `LocalFailureError` refuses with
    `CheckpointIncompleteError` naming the reason and that directory; an
    eviction that fails after the copy is placed leaves the materialization
    standing.
    """
    progress.stage("materializing", detail=checkpoint_id)
    identity = origin.identity()
    source = origin.checkpoint_source_key(checkpoint_id, identity=identity)
    arrival = classify_checkpoint(origin, checkpoint_id, refuse_unreadable=True)
    if arrival.state == "arriving":
        raise CheckpointIncompleteError(
            f"checkpoint {checkpoint_id} is still arriving: {arrival.detail}"
        )
    if arrival.state == "invalid":
        raise CheckpointInvalidError(
            f"checkpoint {checkpoint_id} is invalid: {arrival.detail}"
        )
    if arrival.state == "unsupported":
        raise CheckpointUnsupportedError(
            f"checkpoint {checkpoint_id} is unsupported: {arrival.detail}"
        )

    root = materialization_root(paths, identity.origin_id, checkpoint_id, source_key=source)
    try:
        with database.local_work(root.parent):
            checkpoint = origin.read_checkpoint(checkpoint_id)
            _require_source(origin, checkpoint_id, source)

            reused = _reuse(root, identity.origin_id, checkpoint_id, source)
            if reused is not None:
                _require_source(origin, checkpoint_id, source)
                return _materialization(root, checkpoint, origin, source, modified=reused)

            root.parent.mkdir(parents=True, exist_ok=True)
            directory = root.parent / f"{BUILD_PREFIX}{checkpoint_id}-{uuid.uuid4().hex[:16]}"
            try:
                build = _Build(directory)
                modified = _build(build, origin, checkpoint, identity.origin_id, source)
                _require_source(origin, checkpoint_id, source)
                placed = _place(build, root, identity.origin_id, checkpoint_id, source)
                _require_source(origin, checkpoint_id, source)
            finally:
                shutil.rmtree(directory, ignore_errors=True)
    except database.LocalFailureError as exc:
        raise CheckpointIncompleteError(
            # The refusal of a materialization that failed locally.
            f"checkpoint {checkpoint_id} could not be read on this machine: {exc}"
        ) from exc
    try:
        evict_materializations(paths, identity.origin_id)
    except OSError:
        # Housekeeping: the materialization placed stands.
        pass
    _require_source(origin, checkpoint_id, source)
    return _materialization(root, checkpoint, origin, source, modified=modified if placed is None else placed)


def _require_source(
    origin: OriginStore, checkpoint_id: str, source: tuple[Any, ...]
) -> None:
    """A result describes only the source version classified for this call."""
    current = origin.checkpoint_source_key(checkpoint_id)
    if current != source or source[-1] is None or source[-2] is None:
        raise CheckpointIncompleteError(
            f"checkpoint {checkpoint_id[:12]} is still arriving: its files in the "
            "origin changed while they were being read"
        )


def _materialization(
    root: Path, checkpoint: Checkpoint, origin: OriginStore,
    source: tuple[Any, ...], *, modified: bool
) -> Materialization:
    return Materialization(
        root=str(root),
        db_path=str(root / DATABASE_NAME),
        checkpoint=checkpoint,
        origin=origin,
        source_key=source,
        database_modified=modified,
    )


def counted(progress: Progress, done: int, total: int) -> Progress:
    """The progress one of several checkpoints an operation reads is materialized under.

    A report that carries no counter of its own is given ``done`` of ``total``,
    so the operation's `materializing` counts the checkpoints it reads
    (sharing.md § Progress).
    """
    return _Counted(progress, done, total)


@dataclass(frozen=True)
class _Counted:
    progress: Progress
    done: int
    total: int

    def stage(
        self,
        name: ProgressStage,
        *,
        done: int | None = None,
        total: int | None = None,
        detail: str | None = None,
    ) -> None:
        self.progress.stage(
            name,
            done=self.done if done is None else done,
            total=self.total if total is None else total,
            detail=detail,
        )


def evict_materializations(
    paths: ProjectPaths, origin_id: str, *, keep: int = 8
) -> None:
    """Keep the ``keep`` most recently used finished materializations of one origin.

    A finished materialization past those is removed only once its lease has
    lapsed, so one in use stays; a build directory, or a checkpoint's directory
    that is not finished, likewise. A directory an earlier eviction moved aside
    is removed whatever its age.
    """
    if keep < 0:
        raise ValidationError(f"a materialization cache keeps no negative count: {keep}")
    directory = paths.openphysics_dir / "sharing" / CACHE_DIRNAME / origin_id
    try:
        candidates = [entry for entry in directory.iterdir() if entry.is_dir()]
    except FileNotFoundError:
        return
    finished: list[Path] = []
    for entry in candidates:
        if entry.name.startswith(EVICT_PREFIX):
            shutil.rmtree(entry, ignore_errors=True)
        elif _cache_name(entry.name) and _finished(entry):
            finished.append(entry)
        elif _lease_lapsed(entry):
            _discard(entry)
    finished.sort(
        key=lambda entry: (_last_used_at(entry), _mtime_ns(entry)), reverse=True
    )
    for stale in finished[keep:]:
        if _lease_lapsed(stale):
            _discard(stale)


def _cache_name(name: str) -> bool:
    """Current generations and older cache names participate in eviction.

    Checkpoint-only and full-hash generation names are recognized for cleanup;
    materialization reuse still requires the current path and complete key.
    """
    checkpoint, separator, generation = name.partition(".")
    return is_object_hash(checkpoint) and (
        not separator
        or is_object_hash(generation)
        or (
            len(generation) == _SOURCE_KEY_HASH_LENGTH
            and all(character in "0123456789abcdef" for character in generation)
        )
    )


# --- the build ------------------------------------------------------------


class _Lease:
    """A directory's claim against eviction: its modification time, kept fresh.

    Renewal reads the wall clock, the clock that stamps the modification time
    the lapse is measured against, so time a machine spends asleep counts the
    same on both sides.
    """

    def __init__(self, directory: Path) -> None:
        self._directory = directory
        self._renewed = 0.0

    def renew(self) -> None:
        now = time.time()
        if abs(now - self._renewed) >= _LEASE_RENEW_SECONDS:
            os.utime(self._directory)
            self._renewed = now


class _Build:
    """One build's own directory, held by a token written into it and a lease.

    The build creates the directory once and checks the token before every
    write and before the rename. A directory eviction took from under it — gone,
    or brought back by a write that followed — carries no token of this build's,
    and the build fails rather than place it.
    """

    def __init__(self, directory: Path) -> None:
        directory.mkdir()
        self.directory = directory
        self._token = uuid.uuid4().hex
        (directory / OWNER_FILE_NAME).write_text(self._token, encoding="utf-8")
        self._lease = _Lease(directory)

    def hold(self) -> None:
        """Fail unless the directory is still this build's; renew its lease."""
        try:
            held = (self.directory / OWNER_FILE_NAME).read_text(encoding="utf-8")
            if held != self._token:
                raise FileNotFoundError(self.directory / OWNER_FILE_NAME)
            self._lease.renew()
        except FileNotFoundError as exc:
            raise MaterializationEvictedError(
                f"the materialization build at {self.directory} was evicted while "
                "it ran; materialize the checkpoint again"
            ) from exc

    def release(self) -> None:
        """The last hold, before the rename; the token stays behind."""
        self.hold()
        (self.directory / OWNER_FILE_NAME).unlink()


def _build(
    build: _Build, origin: OriginStore, checkpoint: Checkpoint, origin_id: str,
    source: tuple[Any, ...],
) -> bool:
    """Fill the build's directory with the checkpoint's materialization, and
    answer whether its database did not hash to the manifest's.

    The database is copied, every byte hashed and decompressed as it is read
    (ruling R40), checked to be well-formed, converted, and its rows read
    through the family readers (sharing.md §"Reading a checkpoint"); then the
    settings leaves are written. `state.json` is written last, so a directory
    holding it is finished.
    """
    paths = database.DatabaseDirectoryPaths(build.directory)
    record = checkpoint.manifest.database
    name = checkpoint.checkpoint_id
    build.hold()
    try:
        read = origin.copy_database(name, record, paths.db_path, remembered=False)
    except NotFoundError as exc:
        raise CheckpointIncompleteError(
            f"checkpoint {name} is still arriving: its database is not available"
        ) from exc
    _require_source(origin, name, source)
    if read.key != tuple(source[-1][1:]):
        raise CheckpointIncompleteError(f"checkpoint {name}'s database changed before it was read")
    build.hold()
    fault = read.fault
    if fault is None:
        fault = database.not_well_formed(paths.db_path, record.schema_version)
    if fault is None:
        fault = database.not_converted(paths.db_path)
    if fault is not None:
        raise CheckpointInvalidError(
            f"checkpoint {name} is invalid: its database is not well-formed: {fault}"
        )
    build.hold()
    fault = database.not_left_empty(paths.db_path)
    if fault is not None:
        raise CheckpointInvalidError(f"checkpoint {name} is invalid: {fault}")
    build.hold()
    _write_settings(paths, checkpoint)
    _check_rows(paths, origin, checkpoint, build)
    build.hold()
    now = utc_now()
    _write_state(
        build.directory,
        {
            "sharing_format_version": SHARING_FORMAT_VERSION,
            "reader_rules": READER_RULES,
            "schema_version": SCHEMA_VERSION,
            "origin": origin_id,
            "checkpoint": name,
            "source_key": json.loads(canonical_json(source)),
            "database_modified": not read.verified,
            "completed_at": now,
            "last_used_at": now,
        },
    )
    return not read.verified


def _place(
    build: _Build, root: Path, origin_id: str, checkpoint_id: str,
    source: tuple[Any, ...],
) -> bool | None:
    """Rename a finished build to the checkpoint's directory; ``None`` where it
    took it, and where another process's finished build of the same checkpoint
    stays there instead, whether that one's database hashed wrong.

    A directory already there that is reusable is another process's finished
    build of the same checkpoint: it stays, and this build is discarded. One that
    is not reusable is moved aside, and the rename is tried again. A rename that
    fails with nothing at the checkpoint's directory, which nothing can then
    hold, raises its `OSError` as it came: a local failure of the placing.
    """
    build.release()
    failure: OSError | None = None
    for _ in range(_PLACE_ATTEMPTS):
        try:
            os.rename(build.directory, root)
            return None
        except OSError as exc:
            failure = exc
        if not build.directory.is_dir():
            raise MaterializationEvictedError(
                f"the materialization build at {build.directory} was evicted before "
                "it was placed; materialize the checkpoint again"
            ) from failure
        if not os.path.lexists(root):
            raise failure
        reused = _reuse(root, origin_id, checkpoint_id, source)
        if reused is not None:
            return reused
        state = _read_state(root)
        if (
            state is not None and state.get("completed_at")
            and state.get("source_key") != json.loads(canonical_json(source))
            and not _lease_lapsed(root)
        ):
            raise ConflictError(
                f"checkpoint {checkpoint_id[:12]} changed in the origin, and another "
                f"process still reads its earlier version at {root}; try again shortly"
            ) from failure
        _discard(root)
    raise ConflictError(
        f"the materialization of checkpoint {checkpoint_id} cannot replace the "
        f"directory at {root}, which another process holds open"
    ) from failure


def _discard(directory: Path) -> None:
    """Move a directory aside, then delete it, so nothing finds it half-deleted.

    A directory gone already was discarded by another process. One the platform
    will not move while a file in it is open stays for a later eviction.
    """
    aside = directory.parent / f"{EVICT_PREFIX}{uuid.uuid4().hex[:16]}"
    try:
        os.rename(directory, aside)
    except OSError:
        return
    shutil.rmtree(aside, ignore_errors=True)


# --- the rows -------------------------------------------------------------


def member_reader(origin: OriginStore) -> Callable[[str], bytes]:
    """The verified read of a checkpoint's file object by its hash, for a field
    a family reads from a member file on a checkpoint side: an object absent, or
    whose bytes no longer hash to its name, is a checkpoint still arriving."""

    def read(object_hash: str) -> bytes:
        try:
            return origin.read_object(object_hash)
        except (NotFoundError, ValidationError) as exc:
            raise CheckpointIncompleteError(
                f"the file object {object_hash} a checkpoint names cannot be read "
                f"yet: {exc}"
            ) from exc

    return read


def _write_settings(paths: ProjectPaths, checkpoint: Checkpoint) -> None:
    """Apply each settings family's unit the manifest carries to the
    materialization's own `config.json`.

    A settings family's unit is leaves rather than rows, so it goes through the
    settings write path — the same one an install's `finishing` phase uses —
    into the `config.json` these paths resolve. A comparable checkpoint then
    reads the same leaves a workspace does.

    A payload its family refuses makes the checkpoint invalid, naming the
    family.
    """
    leaves: dict[str, Any] = {}
    for name in SETTINGS_FAMILIES:
        payload = checkpoint.manifest.settings.get(name)
        if payload is None:
            continue
        try:
            carried = family_for(name).deserialize(payload)
        except ValidationError as exc:
            raise CheckpointInvalidError(
                f"checkpoint {checkpoint.checkpoint_id} is invalid: its {name} "
                f"settings are malformed: {_refusal(exc)}"
            ) from exc
        leaves.update(carried)
    paths.update_config(lambda config: {**config, **leaves})


def _refusal(error: BaseException) -> str:
    """Why a row or a settings payload is refused: the reader's own words, or,
    for a row nested deeper than the decoder reads, the reason that says so in
    their place."""
    if isinstance(error, RecursionError):
        # The reason of a row nested too deep to read.
        return "it is nested too deep to read"
    return str(error)


def _check_rows(
    paths: ProjectPaths, origin: OriginStore, checkpoint: Checkpoint, build: _Build
) -> None:
    """Step 4 of reading a checkpoint: every row read through its family's
    reader and checked against its field list, before anything is compared or
    installed.

    Each unit family's units through its serializer and its `deserialize`; each
    file row by the database's own rules; each directory family's published
    objects through its `published`, `file_root_object` and `deserialize`, a
    member's bytes read from the origin where a field needs them. A settings
    family's unit is the manifest's, checked as it was decoded. A row that fails
    makes the checkpoint invalid, as an ill-shaped unit payload does: one its
    family's field list refuses, and one its reader cannot read, a column
    holding a value of a type the schema admits and the reader does not, such
    as text that does not parse as the JSON the column holds, or that nests
    deeper than the decoder reads. A local failure of SQLite's
    (`database.local_failure`) is the machine's, and is raised as it comes;
    the file and member rows' read raises it as `LocalFailureError`, which
    `materialize` refuses as it refuses its other local failures.
    """
    manifest = checkpoint.manifest
    store = OpenPhysicsStore(paths)
    context = CaptureContext(
        store=store, paths=paths, scope=tuple(manifest.scope), origin_id=manifest.origin
    )
    carried = [
        name
        for name in families.FAMILY_REGISTRY
        if SCOPE_KEY_BY_FAMILY.get(name) is None or SCOPE_KEY_BY_FAMILY[name] in manifest.scope
    ]
    reading_family: str | None = None
    try:
        with store.read_transaction() as connection:
            reading = replace(context, connection=connection)
            for name in carried:
                family = families.FAMILY_REGISTRY[name]
                if family.shape != "unit" or name in SETTINGS_FAMILIES:
                    continue
                build.hold()
                reading_family = name
                for unit_id in family.unit_ids(reading):
                    family.deserialize(family.serialize(reading, unit_id))
            reading_family = None
            published = database.published_payloads(
                reading,
                member_reader(origin),
                [name for name in carried if families.FAMILY_REGISTRY[name].shape != "unit"],
            )
        for name, units in published.items():
            family = families.FAMILY_REGISTRY[name]
            if family.shape != "directory":
                continue
            build.hold()
            reading_family = name
            for payload in units.values():
                family.file_root_object(payload)
                deserialize = getattr(family, "deserialize", None)
                if deserialize is not None:
                    deserialize(payload)
    except (ValidationError, NotFoundError, sqlite3.Error, ValueError, RecursionError) as exc:
        if isinstance(exc, sqlite3.Error) and database.local_failure(exc):
            raise
        rows = "a row of its database" if reading_family is None else f"a {reading_family} row"
        raise CheckpointInvalidError(
            f"checkpoint {checkpoint.checkpoint_id} is invalid: {rows} is not one "
            f"its family carries: {_refusal(exc)}"
        ) from exc


# --- state.json -----------------------------------------------------------


def _reuse(
    root: Path, origin_id: str, checkpoint_id: str, source: tuple[Any, ...]
) -> bool | None:
    """Whether ``root`` is reusable, stamping its `last_used_at` and lease when
    it is: ``None`` where it is not, and otherwise whether its database hashed
    wrong.

    A directory evicted between the check and the stamp takes the stamp with it,
    and is not reused.
    """
    state = _reusable_state(root, origin_id, checkpoint_id, source)
    if state is None:
        return None
    try:
        _write_state(root, dict(state, last_used_at=utc_now()))
        os.utime(root)
    except FileNotFoundError:
        return None
    return bool(state.get("database_modified"))


def _read_state(root: Path) -> Mapping[str, Any] | None:
    """`state.json` as it parses, or ``None``."""
    try:
        payload = json.loads((root / STATE_FILE_NAME).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return payload if isinstance(payload, Mapping) else None


def _finished(root: Path) -> bool:
    """Whether ``root``'s `state.json` records a completed build."""
    state = _read_state(root)
    return state is not None and bool(state.get("completed_at"))


def _reusable_state(
    root: Path, origin_id: str, checkpoint_id: str, source: tuple[Any, ...]
) -> Mapping[str, Any] | None:
    """The state of a finished materialization worth reusing, or ``None``: one
    built at this build's format version, under this build's reader's rules and
    schema version, of the same origin, checkpoint and source key, whose
    database is there."""
    payload = _read_state(root)
    if payload is None or not payload.get("completed_at"):
        return None
    if payload.get("sharing_format_version") != SHARING_FORMAT_VERSION:
        return None
    if payload.get("reader_rules") != READER_RULES:
        return None
    if payload.get("schema_version") != SCHEMA_VERSION:
        return None
    if payload.get("origin") != origin_id or payload.get("checkpoint") != checkpoint_id:
        return None
    if payload.get("source_key") != json.loads(canonical_json(source)):
        return None
    if not (root / DATABASE_NAME).is_file():
        return None
    return payload


def _write_state(root: Path, payload: Mapping[str, Any]) -> None:
    """Replace ``root``'s `state.json` whole: written beside it, renamed over it.
    A write that fails removes the file it staged."""
    staged = root / f".{STATE_FILE_NAME}.{uuid.uuid4().hex[:16]}"
    try:
        staged.write_text(
            json.dumps(dict(payload), sort_keys=True, indent=2) + "\n", encoding="utf-8"
        )
        os.replace(staged, root / STATE_FILE_NAME)
    except OSError:
        try:
            staged.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _mtime_ns(root: Path) -> int:
    """The tie-break under a same-second `last_used_at`."""
    try:
        return root.stat().st_mtime_ns
    except OSError:
        return 0


def _last_used_at(root: Path) -> str:
    """What orders the eviction of finished materializations."""
    payload = _read_state(root)
    if payload is None:
        return ""
    value = payload.get("last_used_at") or payload.get("completed_at")
    return str(value) if isinstance(value, str) else ""


def _lease_lapsed(root: Path) -> bool:
    """Whether a directory has gone unrenewed for the whole lease."""
    try:
        modified = root.stat().st_mtime
    except OSError:
        return False
    return time.time() - modified > _LEASE_SECONDS


__all__ = [
    "counted",
    "evict_materializations",
    "materialization_paths",
    "materialization_root",
    "materialization_store",
    "materialize",
]
