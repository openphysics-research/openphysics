"""Workspaces sharing through one origin folder, through the real operations.

A Push is `prepare_push` then `publish_attempt`; a Pull or a Move Base is a
preview from `operations.py` applied through the install. Every workspace is a
real project attached to the one origin, so a checkpoint one of them publishes
is what another reads back through discovery, materialization and history.
"""

from __future__ import annotations

import types
import unicodedata
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from openphysics.sharing import bookkeeping, operations
from openphysics.sharing import install as install_module
from openphysics.sharing.origin import OriginStore
from openphysics.sharing.publish import prepare_push, publish_attempt
from openphysics.sharing.types import Preview
from openphysics.store import OpenPhysicsStore, ensure_project


class Share:
    """One origin folder and the workspaces attached to it."""

    def __init__(self, root: Path, *, audience: str = "collaborators") -> None:
        self.root = root
        self.origin = OriginStore.create(root / "origin", label="shared", audience=audience)  # type: ignore[arg-type]
        self.origin_id = self.origin.identity().origin_id

    def workspace(
        self, name: str, build: Callable[[Path], OpenPhysicsStore] | None = None
    ) -> OpenPhysicsStore:
        """A project attached to the origin, built by ``build`` where one is given."""
        store = build(self.root / name) if build is not None else ensure_project(self.root / name)
        bookkeeping.attach_origin(store, self.origin.identity(), self.origin.root)
        return store

    def push(self, store: OpenPhysicsStore, scope: Sequence[str] = ()) -> str:
        """Publish the workspace's state as one checkpoint; its id."""
        bookkeeping.select_scope(store, self.origin_id, scope)  # type: ignore[arg-type]
        attempt = prepare_push(
            store, store.paths, self.origin, collaborator_name="Ada", scope=tuple(scope)  # type: ignore[arg-type]
        )
        return publish_attempt(store, store.paths, self.origin, attempt.attempt_id).checkpoint_id

    def preview_pull(self, store: OpenPhysicsStore, checkpoint_id: str, **options: Any) -> Preview:
        return operations.preview_pull(store, store.paths, self.origin_id, checkpoint_id, **options)

    def preview_move_base(self, store: OpenPhysicsStore, checkpoint_id: str, **options: Any) -> Preview:
        return operations.preview_move_base(store, store.paths, self.origin_id, checkpoint_id, **options)

    def pull(
        self,
        store: OpenPhysicsStore,
        checkpoint_id: str,
        choices: Mapping[str, str] | None = None,
        **options: Any,
    ) -> Preview:
        """Preview and apply a Pull; the preview it applied."""
        preview = self.preview_pull(store, checkpoint_id, **options)
        refreshed = operations.apply_preview(store, store.paths, preview, choices)
        assert refreshed is None, "the Pull's inputs moved"
        return preview

    def move_base(
        self,
        store: OpenPhysicsStore,
        checkpoint_id: str,
        choices: Mapping[str, str] | None = None,
    ) -> Preview:
        """Preview and apply a Move Base; the preview it applied."""
        preview = self.preview_move_base(store, checkpoint_id)
        refreshed = operations.apply_preview(store, store.paths, preview, choices)
        assert refreshed is None, "the Move Base's inputs moved"
        return preview

    def draft(self, store: OpenPhysicsStore):
        return bookkeeping.read_draft(store, self.origin_id)


def node_rows(store: OpenPhysicsStore) -> dict[str, dict[str, Any]]:
    """Every node's stored row, by label."""
    with store.read_transaction() as conn:
        rows = conn.execute(
            "SELECT node_id, uid, label, content, status, review_state, flagged, flag_reason FROM nodes"
        ).fetchall()
    return {str(row["label"]): dict(row) for row in rows}


def edges(store: OpenPhysicsStore) -> set[tuple[str, str]]:
    """Every dependency edge, as `(dependent label, dependency label)`."""
    with store.read_transaction() as conn:
        rows = conn.execute(
            "SELECT n.label AS dependent, d.label AS dependency FROM dependencies e "
            "JOIN nodes n ON n.node_id = e.node_id "
            "JOIN nodes d ON d.node_id = e.depends_on_node_id"
        ).fetchall()
    return {(str(row["dependent"]), str(row["dependency"])) for row in rows}


def verify(store: OpenPhysicsStore, label: str) -> None:
    """Pass a node's review, which the promotion closure then acts on."""
    store.judge_node(label=label, verdict="NOISSUE", feedback="stands", role_set="reviewer", actor="agent")


# --- destinations -------------------------------------------------------------


class WindowsOs(types.ModuleType):
    """`os` as the install sees it on Windows: `os.name` is `nt`, the rest as is."""

    name = "nt"

    def __init__(self, real: Any) -> None:
        super().__init__("os")
        self._real = real

    def __getattr__(self, item: str) -> Any:
        return getattr(self._real, item)


def caseless(name: str) -> str:
    """A name as a case-folding file system compares it: Unicode's canonical
    caseless form, so case and normalization form both fold."""
    decomposed = unicodedata.normalize("NFD", name)
    return unicodedata.normalize("NFD", decomposed.casefold())


def folded(path: Path) -> Path:
    """``path`` as a case-insensitive filesystem resolves it: each component
    spelled as the entry its directory holds under that name, whatever its case
    or normalization form; ``path`` itself where a component is not there."""
    current = Path(path.anchor)
    for part in path.parts[1:]:
        if (current / part).exists():
            current = current / part
            continue
        matches = [
            child for child in (current.iterdir() if current.is_dir() else ())
            if caseless(child.name) == caseless(part)
        ]
        if not matches:
            return path
        current = matches[0]
    return current


def emulated_present_names(directory: Path) -> frozenset[str]:
    """`_present_names` as a case-insensitive filesystem answers it: the directory
    resolves whatever the case of its components, and its listing spells each
    entry as the directory does."""
    resolved = folded(directory)
    return frozenset(entry.name for entry in resolved.iterdir()) if resolved.is_dir() else frozenset()


def destination(monkeypatch: Any, *, windows: bool, folding: bool) -> None:
    """Make the install see a Windows destination, a case-folding one, or both,
    on this machine's case-sensitive disk."""
    if windows:
        monkeypatch.setattr(install_module, "os", WindowsOs(install_module.os))
    monkeypatch.setattr(install_module, "_case_insensitive", lambda staging: folding)
    if folding:
        monkeypatch.setattr(install_module, "_present_names", emulated_present_names)
        empties = install_module._Removed.empties
        monkeypatch.setattr(
            install_module._Removed, "empties", lambda removed, directory: empties(removed, folded(directory))
        )


# --- imports ----------------------------------------------------------------------


def conversation(store: OpenPhysicsStore, import_id: str, directory: str, members: Mapping[str, str]) -> None:
    """An imported conversation at ``directory`` holding ``members``, its row in
    the transcripts manifest beside the workspace's other conversations."""
    for relative, body in members.items():
        target = store.paths.root / directory / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(body, encoding="utf-8")
    rows = [row for row in store.get_onboarded_transcripts() if row.get("import_id") != import_id]
    store.set_onboarded_transcripts(
        rows
        + [
            {
                "import_id": import_id,
                "share_url": f"https://example.test/share/{import_id}",
                "input_url": f"https://example.test/share/{import_id}",
                "source": "claude",
                "title": "A conversation",
                "status": "imported",
                "build_policy": "buildable",
                "dir": directory,
                "transcript": f"{directory}/transcript.md",
                "raw": f"{directory}/raw.json",
            }
        ]
    )


def conversation_rows(store: OpenPhysicsStore) -> dict[str, str]:
    """Every imported conversation's directory, by import id."""
    return {str(row["import_id"]): str(row["dir"]) for row in store.get_onboarded_transcripts()}
