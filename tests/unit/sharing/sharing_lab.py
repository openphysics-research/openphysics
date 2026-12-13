"""A small laboratory of real projects sharing through one origin.

The Diff and reconciliation tests need what the operations will produce: a
workspace, a collaborator who started from the same checkpoint and diverged, and
the checkpoints both publish, materialized for comparison. A collaborator is a
copy of a project directory, which shares every portable identity with it —
the state an install of that checkpoint would leave. Publishing captures through
the real family serializers into the checkpoint's database, writes the file
objects, the database and the manifest into the origin, and a checkpoint is read
back through `materialize`, so every side of a comparison is the side the
operation would see.
"""

from __future__ import annotations

import shutil
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from openphysics.common import utc_now
from openphysics.sharing.capture import build_manifest, capture
from openphysics.sharing.diff import comparable_checkpoint, comparable_workspace
from openphysics.sharing.materialize import materialize
from openphysics.sharing.origin import OriginStore, checkpoint_id_for
from openphysics.sharing.types import CaptureContext, ComparableState, ProvenanceEntry
from openphysics.store import OpenPhysicsStore, ensure_project

from checkpoint_lab import provenance_for_fixture


#: What a node needs besides its label, content and Goal.
NODE_FIELDS: dict[str, Any] = {
    "description": "a statement",
    "variables_introduced": [],
    "variables_used": [],
    "assumptions": [],
    "actor": "human",
}


class Lab:
    """Projects under one root, publishing into one origin."""

    def __init__(self, root: Path, *, audience: str = "personal") -> None:
        self.root = root
        self.origin = OriginStore.create(root / "origin", label="shared", audience=audience)  # type: ignore[arg-type]
        self._published = 0

    def project(self, name: str) -> OpenPhysicsStore:
        return ensure_project(self.root / name)

    def clone(self, store: OpenPhysicsStore, name: str) -> OpenPhysicsStore:
        """A collaborator who started from ``store`` as it is now.

        The database goes through SQLite's backup rather than a file copy: a live
        database's `-wal` and `-shm` files come and go with its connections, so a
        tree copy that lists them can find them gone.
        """
        database = store.paths.db_path
        destination = self.root / name
        shutil.copytree(
            store.paths.root,
            destination,
            ignore=shutil.ignore_patterns(database.name, f"{database.name}-*"),
        )
        store.backup_database(destination / database.relative_to(store.paths.root))
        return OpenPhysicsStore(destination)

    def publish(
        self,
        store: OpenPhysicsStore,
        *,
        scope: Sequence[str] = (),
        provenance: Sequence[ProvenanceEntry] = (),
    ) -> str:
        """Capture ``store`` and publish it as one checkpoint; its id."""
        self._published += 1
        origin_id = self.origin.identity().origin_id
        context = CaptureContext(
            store=store, paths=store.paths, scope=tuple(scope), origin_id=origin_id  # type: ignore[arg-type]
        )
        snapshot = capture(context, self.root / "staging" / str(self._published))
        for staged in snapshot.objects.values():
            self.origin.write_object(Path(staged).read_bytes())
        manifest = build_manifest(
            snapshot,
            origin_id=origin_id,
            collaborator_name="Ada",
            created_at=utc_now(),
            scope=tuple(scope),  # type: ignore[arg-type]
            provenance=provenance_for_fixture(tuple(provenance)),
        )
        self.origin.write_database(
            checkpoint_id_for(manifest), Path(snapshot.database_path), manifest.database
        )
        return self.origin.write_checkpoint(manifest)

    def checkpoint(
        self,
        store: OpenPhysicsStore,
        checkpoint_id: str,
        scope: Sequence[str] | None = None,
    ) -> ComparableState:
        """A checkpoint materialized under ``store``'s cache, as a comparable side."""
        materialization = materialize(self.origin, checkpoint_id, store.paths)
        return comparable_checkpoint(
            materialization,
            materialization.checkpoint.manifest.scope if scope is None else scope,  # type: ignore[arg-type]
        )

    def workspace(self, store: OpenPhysicsStore, scope: Sequence[str] = ()) -> ComparableState:
        return comparable_workspace(store, store.paths, scope)  # type: ignore[arg-type]


def goal(store: OpenPhysicsStore, label: str) -> str:
    return store.target_create(label=label, deliverables=["a result"], actor="human")["id"]


def node(
    store: OpenPhysicsStore,
    label: str,
    content: str,
    target: str,
    *,
    dependencies: Sequence[str] = (),
    update: bool = False,
    **fields: Any,
) -> str:
    """Store or update a node and return its uid."""
    store.store_node(
        label=label,
        content=content,
        target=target,
        dependencies=list(dependencies),
        may_update=True if update else None,
        **{**NODE_FIELDS, **fields},
    )
    return uid(store, label)


def uid(store: OpenPhysicsStore, label: str) -> str:
    with store.read_transaction() as connection:
        row = connection.execute("SELECT uid FROM nodes WHERE label = ?", (label,)).fetchone()
    assert row is not None, label
    return str(row["uid"])


def write(store: OpenPhysicsStore, relative: str, body: str) -> None:
    path = store.paths.root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")


def record_directory(store: OpenPhysicsStore, name: str, members: dict[str, str]) -> str:
    """A closed round's record directory: its files, and the report citing it."""
    reference = f".openphysics/record/code/{name}"
    for relative, body in members.items():
        write(store, f"{reference}/{relative}", body)
    store.upsert_communication(
        kind="report",
        role_set="calculator",
        payload={"summary": name, "artifacts": [{"kind": "record_dir", "ref": reference}]},
    )
    return reference


def imported(store: OpenPhysicsStore, import_id: str, root: str, members: dict[str, str]) -> None:
    """A directory onboarded as an import root, holding ``members``."""
    for relative, body in members.items():
        write(store, f"{root}/{relative}", body)
    _onboard(store, import_id, root)


def file_import(store: OpenPhysicsStore, import_id: str, root: str, body: bytes) -> None:
    """One copied file onboarded as its own import root."""
    target = store.paths.root / root
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(body)
    _onboard(store, import_id, root)


def import_rows(store: OpenPhysicsStore) -> dict[str, str]:
    """Every copied import's root, by import id."""
    return {str(row["import_id"]): str(row["path"]) for row in store.get_onboarded_files()}


def _onboard(store: OpenPhysicsStore, import_id: str, root: str) -> None:
    rows = [row for row in store.get_onboarded_files() if row.get("import_id") != import_id]
    store.set_onboarded_files(
        rows + [{"import_id": import_id, "path": root, "build_policy": "buildable", "origin": "/elsewhere"}]
    )


def install(store: OpenPhysicsStore, plan: Any) -> None:
    """Apply a resolved plan's unit writes through the families' bulk helpers.

    The install unit owns the real transition; this is its database half for
    the unit families, in the contract's bulk-helper order, enough for a test to
    stand the workspace where an accepted plan leaves it.
    """
    from openphysics.sharing.families import APPLY_ORDER, family_for

    rows: dict[str, list[Any]] = {}
    for key, payload in plan.writes.items():
        family, _, _ = key.partition(":")
        rows.setdefault(family, []).append(payload)
    with store.atomic_write_batch():
        for name in APPLY_ORDER:
            family = family_for(name)
            helper = getattr(family, "APPLY", None)
            if name in rows and helper is not None:
                getattr(store, helper)([family.deserialize(payload) for payload in rows[name]])


def paper(
    store: OpenPhysicsStore,
    identifiers: dict[str, str],
    *,
    build_policy: str = "buildable",
    note: str | None = None,
    **fields: Any,
) -> dict[str, Any]:
    """Register a paper, with one note file beside it when ``note`` is given."""
    row = store.upsert_paper_metadata(
        {
            **identifiers,
            "title": "A paper",
            "authors": ["Ada"],
            "abstract": "An abstract.",
            "publication_year": 2025,
            "bibtex": "@article{x,}",
            "tier": 2,
            "build_policy": build_policy,
            **fields,
        },
        actor="human",
    )
    if note is not None:
        relative = f"literature/{row['folder']}/read.md"
        write(store, relative, note)
        store.insert_paper_note(
            paper_id=int(row["paper_id"]),
            author_role="digester",
            file_path=relative,
            note_id=f"note-{row['paper_id']:016d}",
        )
    return row
