"""Builders for the sharing surface tests: a workspace, a daemon app, an origin.

Checkpoints are written straight into the origin folder, so a test can hold one
in each arrival state: a checkpoint whose database and file objects all verify
is `complete`, one naming an object the folder lacks is `arriving`, a manifest
whose bytes do not hash to its name is `invalid`, and a manifest at a format
version above this build's is `unsupported`. A hand-written checkpoint's
database holds one `guidance_entry` unit and one project file, whose object is
what its arrival turns on. A checkpoint the tests materialize is a real Push
from the workspace.
"""

from __future__ import annotations

import hashlib
import lzma
import sqlite3
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from openphysics.daemon import create_app
from openphysics.service import BackendService
from openphysics.sharing import SHARING_FORMAT_VERSION
from openphysics.sharing.canonical import canonical_json, object_hash
from openphysics.sharing.origin import OriginStore, checkpoint_id_for, manifest_to_json
from openphysics.sharing.publish import prepare_push, publish_attempt
from openphysics.sharing.types import (
    CheckpointDatabase,
    CreatedWith,
    Manifest,
    ProvenanceEntry,
)
from openphysics.store import ensure_project
from openphysics.store.migration import SCHEMA_VERSION, create_schema


@dataclass
class Workspace:
    backend: BackendService
    client: TestClient

    @property
    def store(self) -> Any:
        return self.backend.store

    def revision(self, key: str) -> int:
        return int(self.store.get_revision_snapshot().get(key, 0))


def workspace(root: Path) -> Workspace:
    """An initialized project with a daemon app over it (no lifespan loops)."""
    root.mkdir(parents=True, exist_ok=True)
    ensure_project(root)
    backend = BackendService(root, process="daemon")
    return Workspace(backend=backend, client=TestClient(create_app(service=backend)))


def create_origin(
    ws: Workspace, folder: Path, *, audience: str = "collaborators", label: str = "Group"
) -> str:
    response = ws.client.post(
        "/sharing/origins/create",
        json={"folder": str(folder), "label": label, "audience": audience},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["ok"] is True, body
    return body["origin"]["origin_id"]


def handle(folder: Path) -> OriginStore:
    return OriginStore(folder)


def object_payload(token: str) -> bytes:
    """The bytes of the one file object a checkpoint written for ``token`` names."""
    return canonical_json({"id": token, "title": token, "content": token})


def token_path(token: str) -> str:
    """Where the one file of a checkpoint written for ``token`` lies."""
    return f"write-up/{token}.tex"


def a_database(fill: Callable[[sqlite3.Connection], Any]) -> bytes:
    """A checkpoint database's compressed bytes: created from the schema at this
    build's version and filled by ``fill``."""
    with tempfile.TemporaryDirectory() as scratch:
        path = Path(scratch) / "checkpoint.db"
        conn = sqlite3.connect(path)
        try:
            create_schema(conn)
            fill(conn)
            conn.commit()
            conn.execute("VACUUM")
        finally:
            conn.close()
        return lzma.compress(path.read_bytes(), format=lzma.FORMAT_XZ, preset=6)


def file_rows(conn: sqlite3.Connection, rows: dict[str, str]) -> None:
    conn.executemany(
        "INSERT INTO checkpoint_files (family, anchor, path, object_hash) "
        "VALUES ('research_file', '{\"kind\":\"project\"}', ?, ?)",
        sorted(rows.items()),
    )


def _guidance(conn: sqlite3.Connection, token: str) -> None:
    conn.execute(
        "INSERT INTO project_guidance_entries (id, title, content, ordering, created_at, "
        "updated_at) VALUES (?, ?, ?, 1, '2026-09-27T09:00:00Z', '2026-09-27T09:00:00Z')",
        (token, token, token),
    )


def a_manifest(
    origin: OriginStore,
    database: bytes,
    *,
    name: str,
    created_at: str,
    provenance: tuple[ProvenanceEntry, ...] = (),
) -> Manifest:
    """A manifest of ``origin``'s naming the compressed ``database``."""
    return Manifest(
        format_version=SHARING_FORMAT_VERSION,
        origin=origin.identity().origin_id,
        collaborator_name=name,
        created_at=created_at,
        created_with=CreatedWith(backend="0.1.16"),
        database=CheckpointDatabase(
            hash=hashlib.sha256(database).hexdigest(),
            size=len(database),
            raw_size=len(lzma.decompress(database)),
            schema_version=SCHEMA_VERSION,
        ),
        settings={"research_context": {"research_question": "", "conventions": []}},
        provenance=provenance,
    )


def put_checkpoint(origin: OriginStore, manifest: Manifest, database: bytes) -> str:
    """Write ``database`` and then ``manifest`` into ``origin``: its id."""
    checkpoint_id = checkpoint_id_for(manifest)
    directory = origin.checkpoint_path(checkpoint_id).parent
    directory.mkdir(parents=True, exist_ok=True)
    origin.database_path(checkpoint_id).write_bytes(database)
    return origin.write_checkpoint(manifest)


def write_checkpoint(
    origin: OriginStore,
    *,
    name: str,
    created_at: str,
    token: str,
    write_objects: bool = True,
    provenance: tuple[ProvenanceEntry, ...] = (),
) -> str:
    """A checkpoint of one guidance unit and one file, the file's object written
    unless asked not to."""
    payload = object_payload(token)
    if write_objects:
        origin.write_object(payload)

    def fill(conn: sqlite3.Connection) -> None:
        _guidance(conn, token)
        file_rows(conn, {token_path(token): object_hash(payload)})

    database = a_database(fill)
    manifest = a_manifest(
        origin, database, name=name, created_at=created_at, provenance=provenance
    )
    return put_checkpoint(origin, manifest, database)


def write_import_checkpoint(
    origin: OriginStore,
    *,
    import_id: str,
    root: str,
    members: dict[str, bytes],
    fields: dict[str, Any] | None = None,
    created_at: str = "2026-09-27T09:00:00Z",
    file_root: bool = False,
) -> str:
    """A checkpoint carrying one copied `imported_material` root: its manifest
    row (the family's fields, ``fields`` over them), its root row and a member row
    per one of ``members``, and each member's bytes. With ``file_root``, the root
    is its one member's file, which its root row names."""
    listing = {relative: origin.write_object(payload) for relative, payload in members.items()}
    row = {"import_id": import_id, "path": root, "build_policy": "do_not_build", **(fields or {})}
    if file_root:
        ((_, root_object),) = listing.items()
        rows = [(import_id, "", root_object)]
    else:
        rows = [(import_id, "", None), *((import_id, path, name) for path, name in listing.items())]

    def fill(conn: sqlite3.Connection) -> None:
        conn.execute(
            "INSERT INTO project_state_values (key, value_json, source, updated_at) "
            "VALUES ('wizard.onboarded_files', ?, 'wizard', '2026-09-27T09:00:00Z')",
            (canonical_json([row]).decode("utf-8"),),
        )
        conn.executemany(
            "INSERT INTO checkpoint_directory_members (family, unit_id, path, object_hash) "
            "VALUES ('imported_material', ?, ?, ?)",
            rows,
        )

    database = a_database(fill)
    manifest = a_manifest(origin, database, name="Bob", created_at=created_at)
    return put_checkpoint(origin, manifest, database)


def database_rows(origin: OriginStore, checkpoint_id: str, sql: str) -> list[tuple[Any, ...]]:
    """What ``sql`` reads from a checkpoint's database, off a local copy."""
    with tempfile.TemporaryDirectory() as scratch:
        path = Path(scratch) / "checkpoint.db"
        path.write_bytes(lzma.decompress(origin.database_path(checkpoint_id).read_bytes()))
        conn = sqlite3.connect(path)
        try:
            return [tuple(row) for row in conn.execute(sql)]
        finally:
            conn.close()


def write_object_bytes(origin: OriginStore, digest: str, payload: bytes) -> None:
    """Put ``payload`` at the path of the object named ``digest``, verifying or not."""
    path = origin.object_path(digest)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(payload)


def write_raw_manifest(origin: OriginStore, raw: bytes, *, name: str | None = None) -> str:
    """``raw`` as a checkpoint's manifest, under ``name`` or the id its bytes
    hash to."""
    checkpoint_id = name or object_hash(raw)
    path = origin.checkpoint_path(checkpoint_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(raw)
    return checkpoint_id


def write_invalid_manifest(origin: OriginStore) -> str:
    """A checkpoint file whose bytes do not hash to its name."""
    return write_raw_manifest(origin, b'{"not": "this"}', name="e" * 64)


def write_unsupported_manifest(origin: OriginStore, *, name: str, created_at: str) -> str:
    """A verifying manifest at a format version above this build's."""
    database = a_database(lambda conn: _guidance(conn, "unsupported"))
    raw_payload = manifest_to_json(a_manifest(origin, database, name=name, created_at=created_at))
    raw_payload["format_version"] = SHARING_FORMAT_VERSION + 98
    return write_raw_manifest(origin, canonical_json(raw_payload))


def push(ws: Workspace, origin_id: str, *, collaborator_name: str = "Ada") -> str:
    """A real Push of the workspace into the origin; returns the checkpoint id."""
    surface = ws.backend.sharing
    origin = surface._available_handle(origin_id)
    draft = ws.backend.sharing_draft(origin_id)
    attempt = prepare_push(
        ws.store,
        ws.backend.paths,
        origin,
        collaborator_name=collaborator_name,
        scope=tuple(draft["scope"]),
    )
    return publish_attempt(ws.store, ws.backend.paths, origin, attempt.attempt_id).checkpoint_id


def set_attempt(ws: Workspace, origin_id: str, state: str, checkpoint_id: str = "d" * 64) -> str:
    """A publish attempt of the origin standing in ``state``."""
    row = ws.store.create_sharing_publish_attempt(
        origin_id, checkpoint_id=checkpoint_id, manifest_json="{}"
    )
    if state != "previewed":
        ws.store.set_sharing_publish_attempt_state(row["attempt_id"], state)
    return row["attempt_id"]


#: Bytes the JSON decoder cannot descend, well past the interpreter's limit.
NESTED_TOO_DEEP = b"[" * 100_000 + b"]" * 100_000


def write_rootless_member_checkpoint(origin: OriginStore, *, created_at: str) -> str:
    """A checkpoint of one record directory whose member row has no root row:
    a database that is not well-formed."""
    member = origin.write_object(b"print(1)\n")

    def fill(conn: sqlite3.Connection) -> None:
        conn.execute(
            "INSERT INTO checkpoint_directory_members (family, unit_id, path, object_hash) "
            "VALUES ('record_directory', '.openphysics/record/code/77ab.2_R1', 'run.py', ?)",
            (member,),
        )

    database = a_database(fill)
    return put_checkpoint(
        origin, a_manifest(origin, database, name="Mallory", created_at=created_at), database
    )
