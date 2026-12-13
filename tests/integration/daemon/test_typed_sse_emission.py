"""Verify the four typed SSE revision counters bump on writes.

SSE consumers (the dashboard, critic-loop progress, prenode-queue,
and cluster-graph panels) require four typed events beyond the base
wiring: ``nodes_changed``, ``briefs_changed``, ``cluster_graph_changed``,
``settings_changed``. The contract's event set matches the emitted set
(the once-declared readiness/sessions channels are gone — readiness
invalidation rides ``state_changed``; session state is polled).

Same pattern as ``test_targets_changed_sse.py`` and
``test_bootstrap_live_writes.py``: assert the revision advances on
the underlying write, and assert the source-level SSE generator wiring
emits the event with the correct name.
"""

from __future__ import annotations

import inspect

from openphysics import daemon as daemon_module
from openphysics.service import (
    BackendService,
    briefs_revision,
    changes_revision,
    cluster_graph_revision,
    guidance_revision,
    nodes_revision,
    settings_revision,
)


def test_nodes_revision_bumps_on_store_node(project_root) -> None:
    backend = BackendService(project_root)
    backend.initialize_project()
    before = nodes_revision(backend)
    backend.store.store_node(
        label="alpha",
        description="alpha description",
        content="alpha content $x = 1$",
        variables_introduced=["x"],
        variables_used=[],
        assumptions=[],
    )
    assert nodes_revision(backend) > before


def test_briefs_revision_bumps_on_upsert_communication(project_root) -> None:
    backend = BackendService(project_root)
    backend.initialize_project()
    before = briefs_revision(backend)
    backend.store.upsert_communication(
        kind="brief",
        role_set="calculator",
        target_id=None,
        round=None,
        payload={"success_criteria": ["test"], "failure_modes": ["DO NOT fail"]},
    )
    assert briefs_revision(backend) > before


def test_cluster_graph_revision_bumps_on_base_dag_mutation(project_root) -> None:
    """``cluster-graph-design.md`` §5: every base-DAG mutation
    invalidates the cluster graph lazily. The cartography pipeline
    takes over the bump on real recomputes."""
    backend = BackendService(project_root)
    backend.initialize_project()
    before = cluster_graph_revision(backend)
    backend.store.store_node(
        label="beta",
        description="beta description",
        content="beta content $y = 2$",
        variables_introduced=["y"],
        variables_used=[],
        assumptions=[],
    )
    assert cluster_graph_revision(backend) > before


def test_settings_revision_bumps_on_settings_write(project_root) -> None:
    backend = BackendService(project_root)
    backend.initialize_project()
    before = settings_revision(backend)
    backend.store.update_flag_repair_mode(True)
    assert settings_revision(backend) > before


def test_guidance_revision_bumps_on_guidance_write(project_root) -> None:
    """Both project-guidance write paths bump the persisted ``guidance`` revision
    that drives the ``guidance_changed`` SSE event: the agent propose path
    (``guidance.propose``) and the user's save, each where it adds an entry."""
    backend = BackendService(project_root)
    backend.initialize_project()

    before = guidance_revision(backend)
    backend.store.propose_guidance_entries(
        [{"content": "Prefer the Lorenz gauge for this project."}]
    )
    after_propose = guidance_revision(backend)
    assert after_propose > before

    backend.store.update_project_guidance(
        [{"content": "Work in natural units (hbar = c = 1)."}]
    )
    assert guidance_revision(backend) > after_propose


def test_changes_revision_bumps_on_change_log_write(project_root) -> None:
    """The single change-log channel the activity pulse subscribes to (#85):
    every change_log row write bumps it, regardless of which aggregate the
    mutation also bumped."""
    backend = BackendService(project_root)
    backend.initialize_project()
    before = changes_revision(backend)
    backend.store.store_node(
        label="delta",
        description="delta description",
        content="delta content $w = 4$",
        variables_introduced=["w"],
        variables_used=[],
        assumptions=[],
    )
    assert changes_revision(backend) > before


def test_sse_generator_emits_each_typed_event_name() -> None:
    """Source-level check: the daemon's ``_stream()`` generator reads the
    row-backed channel signatures through the batched snapshot, reads
    the derived attention signature, and yields each contract event name.
    Mirrors the settings-channel SSE path's source
    introspection — keeps the test deterministic without consuming the
    infinite SSE stream from a ``TestClient``. The snapshot ↔ per-channel
    helper equivalence is pinned by
    ``tests/unit/service/test_sse_revision_snapshot.py``."""
    source = inspect.getsource(daemon_module.create_app)
    assert "sse_revision_snapshot" in source, (
        "GET /events does not read the batched revision snapshot"
    )
    assert "attention_revision" in source, (
        "GET /events does not read the derived attention signature"
    )
    for event_name in (
        '"nodes_changed"',
        '"briefs_changed"',
        '"cluster_graph_changed"',
        '"settings_changed"',
        '"changes_changed"',
        '"attention_changed"',
        '"guidance_changed"',
    ):
        assert event_name in source, (
            f"GET /events does not emit a {event_name} frame"
        )


def test_get_does_not_bump_revisions(project_root) -> None:
    backend = BackendService(project_root)
    backend.initialize_project()
    # Seed something readable.
    backend.store.store_node(
        label="gamma",
        description="gamma description",
        content="gamma content $z = 3$",
        variables_introduced=["z"],
        variables_used=[],
        assumptions=[],
    )
    backend.store.upsert_communication(
        kind="brief", role_set="calculator", round=1, payload={"objective": "Read probe."}
    )

    nodes_before = nodes_revision(backend)
    briefs_before = briefs_revision(backend)
    cluster_before = cluster_graph_revision(backend)

    # Reads should not advance any revision counter.
    backend.store.get_node("gamma")
    backend.store.list_nodes()

    assert nodes_revision(backend) == nodes_before
    assert briefs_revision(backend) == briefs_before
    assert cluster_graph_revision(backend) == cluster_before
