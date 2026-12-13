"""Checkpoints written by hand: a manifest, and the database it names.

The tests that need a checkpoint the library would never write — a hostile one,
one missing a part, one at another version — or one written without a Push, build
it here: a database created from `SCHEMA_SQL` at `SCHEMA_VERSION` with whatever
rows a test gives it, compressed as the sender's build compresses it, and a
manifest naming its hash, both placed in the origin's layout
(`checkpoints/<checkpoint-id>/checkpoint.json` and `database.db.xz`).
"""

from __future__ import annotations

import hashlib
import json
import lzma
import sqlite3
import tempfile
from collections.abc import Callable, Mapping
from dataclasses import replace
from pathlib import Path
from typing import Any

from openphysics.sharing import SHARING_FORMAT_VERSION
from openphysics.sharing.canonical import canonical_json
from openphysics.sharing.origin import (
    OriginStore,
    checkpoint_id_for,
    manifest_bytes,
    manifest_to_json,
)
from openphysics.errors import NotFoundError
from openphysics.sharing.types import (
    CaptureContext,
    CapturedSnapshot,
    Checkpoint,
    CheckpointDatabase,
    ComparableState,
    CreatedWith,
    Manifest,
    ProvenanceEntry,
)
from openphysics.store.migration import SCHEMA_VERSION, create_schema


#: What a hand-made manifest says made it.
CREATED_WITH = CreatedWith(backend="0.1.16", frontend=None)

#: The settings payloads a hand-made manifest carries: `research_context`
#: always, `operational_preferences` where the scope carries `preferences`.
RESEARCH_CONTEXT: dict[str, Any] = {"research_question": "", "conventions": []}
PREFERENCES: dict[str, Any] = {
    "staff": [],
    "staff_seeded_preset": None,
    "workflow": {},
    "digester": {},
    "curator": {},
    "summaries": {},
    "search_weights": {},
}


def settings_for(scope: tuple[str, ...]) -> dict[str, dict[str, Any]]:
    """The settings a manifest under ``scope`` carries, each family exactly where
    the scope carries it."""
    settings: dict[str, dict[str, Any]] = {"research_context": dict(RESEARCH_CONTEXT)}
    if "preferences" in scope:
        settings["operational_preferences"] = dict(PREFERENCES)
    return settings


def compress(raw: bytes) -> bytes:
    """``raw`` compressed as the sender's build compresses a database."""
    return lzma.compress(raw, format=lzma.FORMAT_XZ, preset=6)


def a_database(
    mutate: Callable[[sqlite3.Connection], Any] | None = None,
    *,
    schema_version: int = SCHEMA_VERSION,
) -> bytes:
    """A checkpoint database's compressed bytes: created from `SCHEMA_SQL`,
    stamped ``schema_version``, with ``mutate`` run on it first."""
    with tempfile.TemporaryDirectory() as scratch:
        path = Path(scratch) / "checkpoint.db"
        conn = sqlite3.connect(path)
        try:
            create_schema(conn)
            if mutate is not None:
                mutate(conn)
            conn.execute(f"PRAGMA user_version = {schema_version}")
            conn.commit()
            conn.execute("VACUUM")
        finally:
            conn.close()
        return compress(path.read_bytes())


def a_database_written(write: Callable[[Any], Any]) -> bytes:
    """A checkpoint database's compressed bytes, created as the sender's build
    creates one and filled by ``write`` through a store opened on it."""
    from openphysics.sharing import database
    from openphysics.store import OpenPhysicsStore

    with tempfile.TemporaryDirectory() as scratch:
        paths = database.BuildPaths(Path(scratch) / "build")
        database.create(paths)
        write(OpenPhysicsStore(paths))
        database.seal(paths.db_path)
        return compress(paths.db_path.read_bytes())


def record(
    compressed: bytes,
    *,
    schema_version: int = SCHEMA_VERSION,
    raw_size: int | None = None,
) -> CheckpointDatabase:
    """The manifest's record of a compressed database: its raw size is what the
    bytes decompress to unless ``raw_size`` names another."""
    return CheckpointDatabase(
        hash=hashlib.sha256(compressed).hexdigest(),
        size=len(compressed),
        raw_size=len(lzma.decompress(compressed)) if raw_size is None else raw_size,
        schema_version=schema_version,
    )


def a_manifest(database: CheckpointDatabase | None = None, **overrides: Any) -> Manifest:
    """A manifest naming ``database``, or an empty database's record."""
    payload: dict[str, Any] = {
        "format_version": SHARING_FORMAT_VERSION,
        "origin": "origin-3f9c1a7b04e2d856",
        "collaborator_name": "Ada",
        "created_at": "2026-09-27T10:11:12Z",
        "created_with": CREATED_WITH,
        "database": database if database is not None else record(a_database()),
        "scope": (),
        "provenance": (),
    }
    payload.update(overrides)
    payload["provenance"] = provenance_for_fixture(payload["provenance"])
    payload.setdefault("settings", settings_for(tuple(payload["scope"])))
    return Manifest(**payload)


def provenance_for_fixture(entries: tuple[ProvenanceEntry, ...]) -> tuple[ProvenanceEntry, ...]:
    """Writer-shaped local roles for old hand-built test histories.

    One event-free full entry is adopted; all other unspecified entries are
    considerations. Explicit orders remain available for chronology tests.
    """
    next_order = max((entry.order for entry in entries), default=0)
    adopted = False
    shaped = []
    for entry in entries:
        if entry.order == 0 and not entry.units and entry.kind == "full" and not adopted:
            adopted = True
        elif entry.order == 0:
            next_order += 1
            entry = replace(entry, order=next_order)
        shaped.append(entry)
    return tuple(shaped)


def put(
    origin: OriginStore,
    manifest: Manifest | None = None,
    *,
    database: bytes | None = None,
    raw: bytes | None = None,
    name: str | None = None,
) -> str:
    """Write a checkpoint into ``origin`` by hand and return its id.

    ``manifest`` is written as its canonical bytes, or ``raw`` as given under
    ``name`` (its own hash where no name is given); ``database`` is written
    beside it as the compressed database, where one is given.
    """
    if raw is None:
        assert manifest is not None
        raw = manifest_bytes(manifest)
    checkpoint_id = name or hashlib.sha256(raw).hexdigest()
    directory = origin.checkpoint_path(checkpoint_id).parent
    directory.mkdir(parents=True, exist_ok=True)
    if database is not None:
        origin.database_path(checkpoint_id).write_bytes(database)
    origin.checkpoint_path(checkpoint_id).write_bytes(raw)
    return checkpoint_id


def put_database(
    folder: OriginStore,
    mutate: Callable[[sqlite3.Connection], Any] | None = None,
    **overrides: Any,
) -> str:
    """A checkpoint in ``folder`` whose database ``mutate`` fills, under a
    manifest carrying ``overrides``: its id."""
    compressed = a_database(mutate)
    return put(folder, a_manifest(record(compressed), **overrides), database=compressed)


def file_rows(*rows: tuple[str, str]) -> Callable[[sqlite3.Connection], None]:
    """A database mutation adding a `research_file` row at the project anchor
    per ``(path, object_hash)``."""

    def mutate(conn: sqlite3.Connection) -> None:
        conn.executemany(
            "INSERT INTO checkpoint_files (family, anchor, path, object_hash) "
            "VALUES ('research_file', '{\"kind\":\"project\"}', ?, ?)",
            rows,
        )

    return mutate


def guidance_entry(**columns: Any) -> Callable[[sqlite3.Connection], None]:
    """A database mutation adding one `project_guidance_entries` row, its
    ``columns`` over a well-formed row's, written as given."""
    row = {
        "id": "guide-1",
        "title": "A title",
        "content": "Some guidance.",
        "enabled": 1,
        "ordering": 1,
        "author_kind": "human",
        "author_role": None,
        "author_user": "",
        "tags": "[]",
        "created_at": "2026-09-27T10:00:00Z",
        "updated_at": "2026-09-27T10:00:00Z",
        **columns,
    }

    def mutate(conn: sqlite3.Connection) -> None:
        conn.execute(
            f"INSERT INTO project_guidance_entries ({', '.join(row)}) "
            f"VALUES ({', '.join('?' for _ in row)})",
            tuple(row.values()),
        )

    return mutate


def with_files(folder: OriginStore, files: Mapping[str, bytes], **overrides: Any) -> str:
    """A checkpoint in ``folder`` carrying each of ``files`` as a project file,
    its object written first so the checkpoint is complete: its id."""
    rows = [(path, folder.write_object(body)) for path, body in sorted(files.items())]
    return put_database(folder, file_rows(*rows), **overrides)


def put_written(folder: OriginStore, write: Callable[[Any], Any], **overrides: Any) -> str:
    """A checkpoint in ``folder`` whose database ``write`` fills through a
    store, under a manifest carrying ``overrides``: its id."""
    compressed = a_database_written(write)
    return put(folder, a_manifest(record(compressed), **overrides), database=compressed)


def payload(manifest: Manifest) -> dict[str, Any]:
    """A manifest's on-disk shape, as a mutable mapping."""
    return json.loads(canonical_json(manifest_to_json(manifest)))


def database_copy(origin: OriginStore, checkpoint_id: str, destination: Path) -> Path:
    """A checkpoint's database decompressed at ``destination``, read straight off
    the origin's file, as a test inspects or derives one."""
    destination.write_bytes(lzma.decompress(origin.database_path(checkpoint_id).read_bytes()))
    return destination


def rewrite(
    origin: OriginStore,
    checkpoint_id: str,
    *,
    mutate: Callable[[sqlite3.Connection], Any] | None = None,
    manifest: Callable[[Manifest], Manifest] | None = None,
    raw_database: Callable[[bytes], bytes] | None = None,
) -> str:
    """A checkpoint derived from ``checkpoint_id``: its database with ``mutate``
    run on it and compressed again, or its compressed bytes passed through
    ``raw_database``, under its manifest naming the new database and passed
    through ``manifest``: the new checkpoint's id."""
    source = origin.read_checkpoint(checkpoint_id).manifest
    with tempfile.TemporaryDirectory() as scratch:
        path = database_copy(origin, checkpoint_id, Path(scratch) / "checkpoint.db")
        if mutate is not None:
            conn = sqlite3.connect(path)
            try:
                mutate(conn)
                conn.commit()
                conn.execute("VACUUM")
            finally:
                conn.close()
        raw_size = path.stat().st_size
        compressed = compress(path.read_bytes())
    if raw_database is not None:
        compressed = raw_database(origin.database_path(checkpoint_id).read_bytes())
        try:
            raw_size = len(lzma.decompress(compressed))
        except lzma.LZMAError:
            pass
    derived = replace(
        source,
        database=replace(
            source.database,
            hash=hashlib.sha256(compressed).hexdigest(),
            size=len(compressed),
            raw_size=raw_size,
        ),
    )
    if manifest is not None:
        derived = manifest(derived)
    return put(origin, derived, database=compressed)


def rows(origin: OriginStore, checkpoint_id: str, sql: str) -> list[tuple[Any, ...]]:
    """What ``sql`` reads from a checkpoint's database, off a local copy."""
    with tempfile.TemporaryDirectory() as scratch:
        path = database_copy(origin, checkpoint_id, Path(scratch) / "checkpoint.db")
        conn = sqlite3.connect(path)
        try:
            return [tuple(row) for row in conn.execute(sql)]
        finally:
            conn.close()


def identity(manifest: Manifest) -> str:
    return checkpoint_id_for(manifest)


# --- what a capture or a checkpoint carries -----------------------------------


def snapshot_rows(snapshot: CapturedSnapshot, sql: str) -> list[tuple[Any, ...]]:
    """What ``sql`` reads from the database a capture built."""
    with tempfile.TemporaryDirectory() as scratch:
        path = Path(scratch) / "checkpoint.db"
        path.write_bytes(lzma.decompress(Path(snapshot.database_path).read_bytes()))
        conn = sqlite3.connect(path)
        try:
            return [tuple(row) for row in conn.execute(sql)]
        finally:
            conn.close()


class _Staged:
    """A capture's staged objects, read as a checkpoint side reads an origin's."""

    def __init__(self, snapshot: CapturedSnapshot) -> None:
        self._objects = snapshot.objects

    def read_object(self, object_hash: str) -> bytes:
        staged = self._objects.get(object_hash)
        if staged is None:
            raise NotFoundError(f"object {object_hash} was not staged")
        return Path(staged).read_bytes()


def snapshot_payloads(
    snapshot: CapturedSnapshot, scope: tuple[str, ...] | None = None
) -> dict[str, dict[str, dict[str, Any]]]:
    """Every payload a capture carries, per family and unit id: read back from
    the database it built as a checkpoint side reads one, its members from the
    staged objects, and its settings as the manifest carries them.

    The manifest is built under ``scope``, by default the scope the snapshot's
    settings agree with: `preferences` where they carry
    `operational_preferences`, and none otherwise."""
    from openphysics.sharing.capture import build_manifest
    from openphysics.sharing.database import DatabaseDirectoryPaths
    from openphysics.sharing.diff import state_payloads
    from openphysics.store import OpenPhysicsStore

    if scope is None:
        scope = ("preferences",) if "operational_preferences" in snapshot.settings else ()
    manifest = build_manifest(
        snapshot,
        origin_id="origin-3f9c1a7b04e2d856",
        collaborator_name="Ada",
        created_at="2026-09-27T10:11:12Z",
        scope=scope,  # type: ignore[arg-type]
        provenance=(),
    )
    with tempfile.TemporaryDirectory() as scratch:
        paths = DatabaseDirectoryPaths(Path(scratch) / "snapshot")
        paths.root.mkdir()
        paths.db_path.write_bytes(lzma.decompress(Path(snapshot.database_path).read_bytes()))
        paths.config_path.write_text("{}\n", encoding="utf-8")
        store = OpenPhysicsStore(paths)
        payloads = state_payloads(
            ComparableState(
                label="snapshot",
                context=CaptureContext(store=store, paths=paths, scope=tuple(scope)),  # type: ignore[arg-type]
                checkpoint=Checkpoint(checkpoint_id=checkpoint_id_for(manifest), manifest=manifest),
                origin=_Staged(snapshot),  # type: ignore[arg-type]
            )
        )
    for name, payload in snapshot.settings.items():
        payloads[name] = {"project": dict(payload)}
    return payloads


def published(
    origin: OriginStore, checkpoint_id: str, paths: Any
) -> dict[str, dict[str, dict[str, Any]]]:
    """Every payload a published checkpoint carries, per family and unit id, as
    the Diff reads it materialized under ``paths``."""
    from openphysics.sharing.diff import comparable_checkpoint, state_payloads
    from openphysics.sharing.materialize import materialize

    materialization = materialize(origin, checkpoint_id, paths)
    return state_payloads(
        comparable_checkpoint(materialization, materialization.checkpoint.manifest.scope)
    )


__all__ = [
    "CREATED_WITH",
    "PREFERENCES",
    "RESEARCH_CONTEXT",
    "settings_for",
    "a_database",
    "a_database_written",
    "a_manifest",
    "compress",
    "database_copy",
    "file_rows",
    "guidance_entry",
    "identity",
    "payload",
    "published",
    "put",
    "put_database",
    "put_written",
    "record",
    "rewrite",
    "rows",
    "snapshot_payloads",
    "snapshot_rows",
    "with_files",
]
