"""Fixtures for the sharing framework's tests.

`publish` captures into a staging directory, copies each staged file object and
the database into the origin, then writes the manifest, with none of
`publish.py`'s attempt bookkeeping. The fake families the registry is loaded with live in
`fake_families.py`. `twelve_rounds` is a long keep-both history between two
collaborators, built once for the tests that read it.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from openphysics.common import utc_now
from openphysics.sharing import families, operations
from openphysics.sharing.capture import build_manifest, capture
from openphysics.sharing.origin import OriginStore, checkpoint_id_for
from openphysics.sharing.types import CaptureContext, DirectoryPlan, FileAnchor, FilePlan, Preview
from openphysics.store import OpenPhysicsStore, ensure_project

from checkpoint_lab import provenance_for_fixture
from install_lab import Share
from sharing_lab import write


@pytest.fixture()
def register_families(monkeypatch: pytest.MonkeyPatch):
    """Replace the family registry with the fakes a test hands in, beside the
    real settings families a test hands no fake of: a capture writes their
    payloads into every manifest the scope carries them in, as a build does."""
    real = families.FAMILY_REGISTRY

    def register(*fakes: Any) -> dict[str, Any]:
        registry = {fake.name: fake for fake in fakes}
        for name in families.SETTINGS_FAMILIES:
            registry.setdefault(name, real[name])
        monkeypatch.setattr(families, "FAMILY_REGISTRY", registry)
        return registry

    return register


@pytest.fixture()
def applied_rows(monkeypatch: pytest.MonkeyPatch) -> list[list[dict[str, Any]]]:
    """Record every call to the bulk helper the fake unit family's `APPLY` names,
    in place of the store's own `apply_shared_nodes`."""
    calls: list[list[dict[str, Any]]] = []

    def apply_shared_nodes(self: OpenPhysicsStore, rows: Any) -> None:
        calls.append([dict(row) for row in rows])

    monkeypatch.setattr(
        OpenPhysicsStore, "apply_shared_nodes", apply_shared_nodes, raising=False
    )
    return calls


@pytest.fixture()
def workspace(tmp_path: Path) -> OpenPhysicsStore:
    """An initialized project to capture from."""
    root = tmp_path / "workspace"
    root.mkdir()
    return ensure_project(root)


@pytest.fixture()
def origin_store(tmp_path: Path) -> OriginStore:
    """An origin to publish into."""
    return OriginStore.create(
        tmp_path / "shared", label="Group calculations", audience="personal"
    )


@pytest.fixture()
def silent_device() -> Iterator[str]:
    """The path of a device that answers no read: the far end of a
    pseudo-terminal nothing writes to. Closing it when the test ends releases
    any reader still waiting on it."""
    if not hasattr(os, "openpty"):
        pytest.skip("a pseudo-terminal needs POSIX")
    controller, device = os.openpty()
    try:
        yield os.ttyname(device)
    finally:
        os.close(device)
        os.close(controller)


@pytest.fixture()
def publish(tmp_path: Path, origin_store: OriginStore):
    """Capture the workspace and publish it as one checkpoint."""
    attempts = {"count": 0}

    def _publish(
        context: CaptureContext,
        *,
        collaborator_name: str = "Ada",
        provenance: Any = (),
    ) -> str:
        attempts["count"] += 1
        staging = tmp_path / "staging" / str(attempts["count"])
        snapshot = capture(context, staging)
        for staged in snapshot.objects.values():
            origin_store.write_object(Path(staged).read_bytes())
        manifest = build_manifest(
            snapshot,
            origin_id=origin_store.identity().origin_id,
            collaborator_name=collaborator_name,
            created_at=utc_now(),
            scope=context.scope,
            provenance=provenance_for_fixture(provenance),
        )
        origin_store.write_database(
            checkpoint_id_for(manifest), Path(snapshot.database_path), manifest.database
        )
        return origin_store.write_checkpoint(manifest)

    return _publish


@pytest.fixture()
def project_file(workspace: OpenPhysicsStore):
    """Write a file under the project root and return the plan that claims it."""

    def _write(relative: str, body: str) -> FilePlan:
        path = workspace.paths.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")
        return FilePlan(
            family="research_file",
            anchor=FileAnchor(kind="project"),
            path=relative,
            source=relative,
        )

    return _write


@pytest.fixture()
def record_directory(workspace: OpenPhysicsStore):
    """Write a record directory and return the plan that carries it whole."""

    def _write(relative: str, members: dict[str, str]) -> DirectoryPlan:
        root = workspace.paths.root / relative
        for name, body in members.items():
            member = root / name
            member.parent.mkdir(parents=True, exist_ok=True)
            member.write_text(body, encoding="utf-8")
        return DirectoryPlan(
            family="record_directory",
            unit_id=relative,
            path=relative,
            source=relative,
            fields={"path": relative},
        )

    return _write


@pytest.fixture()
def unreadable():
    """Take a path's permissions away for the test, and give them back after.

    ``mode`` is what the path is left with: none by default, or `0o400` for a
    directory that can be listed but not searched.

    Skips where a mode does not bind the reading user: on Windows, where
    `chmod(0)` only sets the read-only attribute, and for a privileged process.
    """
    if sys.platform == "win32" or (hasattr(os, "geteuid") and os.geteuid() == 0):
        pytest.skip("needs a file mode the reading user cannot bypass")
    taken: list[tuple[Path, int]] = []

    def take(path: Path, mode: int = 0) -> Path:
        taken.append((path, path.stat().st_mode))
        path.chmod(mode)
        return path

    yield take
    for path, mode in reversed(taken):
        path.chmod(mode)


class Pingpong:
    """Ada and Bob pulling each other's newest checkpoint in turn, every copy
    kept both, for ``rounds`` rounds; then the next puller's edit.

    Each round the one whose turn it is edits `write-up/y.tex`, previews a Pull
    of the other's newest checkpoint, answers `keep_both` wherever it is
    offered, applies it and pushes; from the third round on each side's file
    arrives on the other as a renamed copy, and each Pull records the
    substitution."""

    def __init__(self, root: Path, rounds: int) -> None:
        self.share = Share(root)
        self.ada = self.share.workspace("ada")
        self.bob = self.share.workspace("bob")
        write(self.ada, "write-up/y.tex", "ada 0\n")
        self.newest = self.share.push(self.ada)
        self.share.pull(self.bob, self.newest)
        for round_ in range(1, rounds + 1):
            puller = self._edit(round_)
            preview = self.share.preview_pull(puller, self.newest)
            plan = preview.plan
            answers = {
                choice_id: (
                    "keep_both"
                    if "keep_both" in plan.choices[choice_id].options
                    else plan.choices[choice_id].options[0]
                )
                for choice_id in (plan.unresolved if plan is not None else ())
            }
            assert operations.apply_preview(puller, puller.paths, preview, answers) is None
            self.newest = self.share.push(puller)
        self.puller = self._edit(rounds + 1)

    def _edit(self, round_: int) -> Any:
        puller, name = (self.bob, "bob") if round_ % 2 else (self.ada, "ada")
        write(puller, "write-up/y.tex", f"{name} {round_}\n")
        return puller

    def preview(self) -> Preview:
        """The next puller's Pull preview of the other's newest checkpoint."""
        return self.share.preview_pull(self.puller, self.newest)


@pytest.fixture(scope="session")
def twelve_rounds(tmp_path_factory: pytest.TempPathFactory) -> Pingpong:
    """Twelve rounds of `Pingpong`, built once; a test that moves one of its
    manifests away puts it back."""
    return Pingpong(tmp_path_factory.mktemp("twelve-rounds"), rounds=12)
