"""Stage drift on the attention surface.

A Stage narrative that no longer describes its products is only actionable if
the orchestrator hears about it. The count rides the same two paths the curator
poke does — the ``pokes`` subscription the status render reads, and the
serve-time ``state.*`` key a ``status_instruction`` can gate on — so one datum
reaches the agent once, through machinery that already exists.
"""

from __future__ import annotations

from pathlib import Path

from openphysics.service import BackendService
from openphysics.skills.composer.state_namespaces import (
    SERVE_STATE_KEYS,
    validate_predicate_key,
)


NODE_FIELDS = {
    "description": "curated",
    "content": "I(s) = 1",
    "variables_introduced": [],
    "variables_used": [],
    "assumptions": [],
}


def _service(project_root: Path) -> BackendService:
    service = BackendService(project_root)
    service.initialize_project()
    return service


def _curated_stage(service: BackendService, *, stem: str, product: str) -> str:
    draft = service.store.store_prenode(
        label_stem=stem, description="d", content="c", actor="human"
    )
    handle = draft.draft.draft_handle
    service.store.store_node(
        label=product, draft_handle=handle, actor="human",
        override_review=True, **NODE_FIELDS,
    )
    service.store.mark_draft_resolved(
        draft_handle=handle, resolution_state="resolved", note="curated"
    )
    return handle


def _drift(service: BackendService, product: str) -> None:
    service.store.store_node(
        label=product, content="moved on", actor="human", may_update=True
    )


def _pokes(service: BackendService) -> dict:
    return (service._subscription_pokes()["data"] or {}).get("pokes") or {}


def _serve_state(service: BackendService) -> tuple[dict, dict]:
    return service._derive_serve_state(
        config=service.store.load_config(),
        role_set_key="orchestrator",
        session_id=None,
    )


def test_no_drift_raises_no_poke_and_leaves_the_key_false(project_root: Path) -> None:
    service = _service(project_root)
    _curated_stage(service, stem="current", product="STILL_TRUE")

    assert "stage_drift" not in _pokes(service)
    state, details = _serve_state(service)
    assert state["state.stage_drift_active"] is False
    assert "state.stage_drift_active" not in details


def test_a_drifted_stage_raises_the_poke_and_the_serve_key(project_root: Path) -> None:
    service = _service(project_root)
    handle = _curated_stage(service, stem="drifted", product="MOVED_ON")
    _drift(service, "MOVED_ON")

    poke = _pokes(service)["stage_drift"]
    assert poke["count"] == 1
    # The instruction dispatches repair per Stage, so the poke names the
    # drifted handles rather than reducing them to a count.
    assert poke["handles"] == [handle]
    assert poke["reason"] == f"1 Stage(s) behind the graph: {handle}."

    state, details = _serve_state(service)
    assert state["state.stage_drift_active"] is True
    assert details["state.stage_drift_active"] == "1 behind"


def test_the_serve_key_is_registered_for_serve_time_predicates() -> None:
    """A status_instruction may only gate on the derived serve keys; an
    unregistered one warns and never fires."""
    assert "state.stage_drift_active" in SERVE_STATE_KEYS
    assert validate_predicate_key("state.stage_drift_active")


def _open_stage(service: BackendService, *, stem: str, product: str) -> str:
    draft = service.store.store_prenode(
        label_stem=stem, description="d", content="c", actor="human"
    )
    handle = draft.draft.draft_handle
    service.store.store_node(
        label=product, draft_handle=handle, actor="human",
        override_review=True, **NODE_FIELDS,
    )
    return handle


def test_a_stage_whose_prenode_is_gone_reads_stale_and_draws_no_poke(
    project_root: Path,
) -> None:
    """Nothing can update a narrative that is gone, so the Stage reads out of
    date in the graph and no agent is told to update it. The Stage whose
    prenode stands is in both, as before."""
    service = _service(project_root)
    narrated = _curated_stage(service, stem="narrated", product="NARRATED")
    husk_gone = _curated_stage(service, stem="husk_gone", product="ORPHANED")
    service.store.delete_node(label=husk_gone, actor="human")
    _drift(service, "NARRATED")
    _drift(service, "ORPHANED")

    staleness = service.store.stage_staleness()
    assert staleness[narrated]["stale"] is True
    assert staleness[husk_gone]["stale"] is True
    assert service.store.count_stale_stages() == 1
    assert _pokes(service)["stage_drift"]["handles"] == [narrated]
    state, details = _serve_state(service)
    assert details["state.stage_drift_active"] == "1 behind"


def test_a_stage_resolved_at_its_prenodes_deletion_takes_a_replacement_out_of_date(
    project_root: Path,
) -> None:
    """The prenode of an open Stage that lists a product is deleted: the Stage
    is resolved, and a replacement recorded on it starts out of date. It has
    no narrative, so it draws no poke."""
    service = _service(project_root)
    handle = _open_stage(service, stem="half_curated", product="FIRST")
    service.store.delete_node(label=handle, actor="human")
    service.store.store_node(
        label="REPLACEMENT", draft_handle=handle, actor="human",
        override_review=True, **NODE_FIELDS,
    )

    assert service.store.stage_staleness()[handle]["stale"] is True
    assert service.store.count_stale_stages() == 0
    assert "stage_drift" not in _pokes(service)
    state, _details = _serve_state(service)
    assert state["state.stage_drift_active"] is False
