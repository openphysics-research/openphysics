"""`sse_revision_snapshot` stays equal to the per-channel helpers.

The SSE loop reads the row-backed channel signatures through one batched
snapshot; the per-channel helpers (`targets_revision`, …) remain the canonical
single-channel reads documenting each channel's bump semantics. This pins the
two against each other so neither the key mapping (`nodes` → stored key
`graph`) nor a newly added channel can drift silently.
"""

from __future__ import annotations

from pathlib import Path

from openphysics.service import (
    BackendService,
    briefs_revision,
    changes_revision,
    cluster_graph_revision,
    guidance_revision,
    liveness_revision,
    nodes_revision,
    settings_revision,
    sharing_checkpoints_revision,
    sharing_draft_revision,
    sharing_origins_revision,
    sse_revision_snapshot,
    targets_revision,
)

CHANNEL_HELPERS = {
    "targets": targets_revision,
    "guidance": guidance_revision,
    "nodes": nodes_revision,
    "briefs": briefs_revision,
    "cluster_graph": cluster_graph_revision,
    "settings": settings_revision,
    "changes": changes_revision,
    "liveness": liveness_revision,
    "sharing_origins": sharing_origins_revision,
    "sharing_checkpoints": sharing_checkpoints_revision,
    "sharing_draft": sharing_draft_revision,
}


def _assert_snapshot_matches_helpers(service: BackendService) -> None:
    snapshot = sse_revision_snapshot(service)
    assert set(snapshot) == set(CHANNEL_HELPERS)
    for channel, helper in CHANNEL_HELPERS.items():
        assert snapshot[channel] == helper(service), channel


def test_snapshot_matches_helpers_on_fresh_project(project_root: Path) -> None:
    service = BackendService(project_root)
    service.initialize_project()
    _assert_snapshot_matches_helpers(service)


def test_snapshot_tracks_channel_bumps(project_root: Path) -> None:
    service = BackendService(project_root)
    service.initialize_project()
    before = sse_revision_snapshot(service)
    service.store.target_create(label="T", deliverables=["x"], actor="human")
    after = sse_revision_snapshot(service)
    assert after["targets"] > before["targets"]
    _assert_snapshot_matches_helpers(service)


def test_snapshot_all_zero_when_uninitialized(project_root: Path) -> None:
    service = BackendService(project_root)
    snapshot = sse_revision_snapshot(service)
    assert snapshot == {channel: 0 for channel in CHANNEL_HELPERS}
