"""The target-edit guard reaches the agent as the documented error envelope.

The guard raises `ConflictError`, not `ValidationError`, so the MCP boundary has
to catch both: otherwise a refusal the agent must read and act on arrives as a
raw exception. Exercised through the tools against a real backend — the
store-level suite pins the guard's decisions, this pins how they leave the
process.
"""

from __future__ import annotations

from pathlib import Path

from openphysics.mcp import target_tools
from openphysics.service import BackendService


NODE_FIELDS = {
    "description": "curated",
    "content": "I(s) = 1",
    "variables_introduced": [],
    "variables_used": [],
    "assumptions": [],
}


def _backend_with_curated_target(project_root: Path, make_curatable) -> BackendService:
    backend = BackendService(project_root)
    backend.initialize_project()
    target = backend.store.target_create(label="Guarded target", deliverables=["d"])
    draft = backend.store.store_prenode(
        label_stem="s_channel_integral",
        description="d",
        content="c",
        target=target["id"],
        revision=target["revision"],
        role_set="calculator",
    )
    handle = draft.draft.draft_handle
    make_curatable(backend.store, handle)
    backend.store.store_node(label="PROMOTED", draft_handle=handle, **NODE_FIELDS)
    backend.store.mark_draft_resolved(
        draft_handle=handle, resolution_state="resolved", note="curated"
    )
    return backend


def test_update_target_under_the_guard_returns_the_error_envelope(
    project_root: Path, make_curatable
) -> None:
    backend = _backend_with_curated_target(project_root, make_curatable)

    text = target_tools.target_update_target(
        backend, label="Guarded target", deliverables=["reworked"]
    )

    assert "rejected" in text
    assert "curated stable nodes" in text
    assert backend.store.target_get(
        backend.resolve_target("Guarded target")
    )["pending_edit"] is None


def test_the_guard_refusal_does_not_send_the_agent_to_a_transition(
    project_root: Path, make_curatable
) -> None:
    """The condition is permanent — no lifecycle move clears it — so the refusal
    points at creating a new target rather than at any state change."""
    backend = _backend_with_curated_target(project_root, make_curatable)

    text = target_tools.target_update_target(
        backend, label="Guarded target", deliverables=["reworked"]
    )

    assert "curated stable nodes" in text
    assert "reopen" not in text.lower()
    assert "create a new target" in text
