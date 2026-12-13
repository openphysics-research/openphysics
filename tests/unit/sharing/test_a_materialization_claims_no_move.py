"""A call that builds a checkpoint's materialization claims no move of the
`settings` revision it did not make (`daemon.py`, the write boundary).

The materialization's database holds no revision row, so its settings write
moves nothing and adds nothing to the thread's tally; a move another process
makes meanwhile is that process's, and the engine invalidates what it derived
from the settings.
"""

from __future__ import annotations

import threading
from pathlib import Path

from fastapi.testclient import TestClient

from openphysics.daemon import create_app
from openphysics.service import BackendService
from openphysics.store import OpenPhysicsStore
from openphysics.store._internal import settings_moves_on_this_thread

from install_lab import Share
from sharing_lab import goal, node


def test_a_restore_while_another_process_moves_settings_is_not_claimed(tmp_path: Path) -> None:
    share = Share(tmp_path, audience="personal")
    theirs = share.workspace("theirs")
    node(theirs, "X", "x0", goal(theirs, "G"))
    checkpoint = share.push(theirs)

    root = tmp_path / "served"
    root.mkdir()
    backend = BackendService(root)
    backend.initialize_project()
    invalidations: list[str] = []
    original_invalidation = backend.invalidate_external_settings_revision

    def recorded() -> None:
        invalidations.append("external")
        original_invalidation()

    backend.invalidate_external_settings_revision = recorded  # type: ignore[method-assign]
    http = TestClient(create_app(service=backend))
    # The first write gives the engine's observer its baseline.
    assert http.post("/settings/flag-repair-mode", json={"enabled": True}).status_code == 200
    invalidations.clear()

    restore = backend.sharing_restore_workspace
    seen: dict[str, int] = {}

    def with_a_move_meanwhile(**kwargs):
        tally = settings_moves_on_this_thread()
        revision = backend.store.get_revision("settings")
        try:
            return restore(**kwargs)
        finally:
            seen["tally"] = settings_moves_on_this_thread() - tally
            seen["revision"] = backend.store.get_revision("settings") - revision
            other = threading.Thread(
                target=lambda: OpenPhysicsStore(backend.paths).bump_settings_revision(actor="agent")
            )
            other.start()
            other.join()

    backend.sharing_restore_workspace = with_a_move_meanwhile  # type: ignore[method-assign]

    response = http.post(
        "/sharing/restore-workspace",
        json={"folder": str(share.origin.root), "checkpoint": checkpoint},
    )

    assert response.status_code == 200 and response.json()["ok"], response.text
    assert seen["tally"] == seen["revision"]
    assert invalidations == ["external"]
