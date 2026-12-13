"""Verify the daemon's persisted ``targets`` revision bumps on every write.

The revision lives in ``project_state_revisions.targets`` and is bumped
inside the same SQL transaction as every target write. SQLite is the
cross-process boundary between the daemon and the separately-spawned
MCP server (``architecture.md`` §"MCP server independence"), so MCP
writes from a different process bump the same row the daemon SSE
generator polls. Per ``daemon-api-contract.md`` §SSE + §Targets.
"""

from __future__ import annotations

from openphysics.mcp import target_tools
from openphysics.service import BackendService, targets_revision


def test_revision_counter_bumps_on_each_write_path(project_root) -> None:
    backend = BackendService(project_root)
    backend.initialize_project()

    before = targets_revision(backend)

    rest_target = backend.store.target_create(label="Target A", deliverables=["x"])
    after_create = targets_revision(backend)
    assert after_create > before

    backend.store.target_propose(label="Target B", deliverables=["y"])
    after_propose = targets_revision(backend)
    assert after_propose > after_create

    backend.target_update(rest_target["id"], label="Target A renamed")
    after_update = targets_revision(backend)
    assert after_update > after_propose

    # GET does not bump the revision.
    backend.target_get(rest_target["id"])
    assert targets_revision(backend) == after_update


def test_mcp_target_tools_also_bump_revision(project_root) -> None:
    backend = BackendService(project_root)
    backend.initialize_project()

    before = targets_revision(backend)
    target_tools.target_propose(backend, label="Via MCP", type="essential")
    assert targets_revision(backend) > before

    after_first = targets_revision(backend)
    target_tools.target_propose(backend, label="Via MCP proposed")
    assert targets_revision(backend) > after_first


def test_separate_process_mcp_writes_visible_to_daemon(project_root) -> None:
    """Cross-process check: an MCP-process backend's target write is
    visible to a separately-constructed daemon-process backend's
    revision read. Mirrors the real topology where the MCP server runs
    in its own process and shares only the SQLite database with the
    daemon (``architecture.md`` §"MCP server independence")."""
    daemon_backend = BackendService(project_root, process="daemon")
    daemon_backend.initialize_project()
    mcp_backend = BackendService(project_root, process="mcp")

    before = targets_revision(daemon_backend)
    target_tools.target_propose(mcp_backend, label="Cross-process target")
    assert targets_revision(daemon_backend) > before


def test_target_update_with_no_changes_does_not_bump_revision(
    project_root,
) -> None:
    """A no-op update (same field values) must not advance the counter
    or the daemon will emit spurious ``targets_changed`` events."""
    backend = BackendService(project_root)
    backend.initialize_project()
    target = backend.store.target_create(label="Target", deliverables=["x"])
    after_create = targets_revision(backend)

    # Re-apply the same label; the store's per-field diff skips the write.
    backend.target_update(target["id"], label="Target")
    assert targets_revision(backend) == after_create
