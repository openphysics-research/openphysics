"""Dispatch-flow triggers for the target lifecycle (#81).

The new ``queued`` / ``inflight`` states are driven by existing tool calls, not
hooks: ``queued`` from the orchestrator's ``get_status`` reconciliation, and
``inflight`` from ``comm.write_brief`` naming the target. These cover the two
service-level producers those entry points call.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from openphysics.logging import read_log_records
from openphysics.service import BackendService


def _service(project_root: Path) -> BackendService:
    service = BackendService(project_root)
    service.initialize_project()
    return service


def test_queued_reconciliation_tracks_active(project_root: Path) -> None:
    """An active ``ready`` target queues; deactivating it un-queues."""
    service = _service(project_root)
    target = service.store.target_create(label="T", state="ready")  # state='ready', inactive
    tid = target["id"]

    # Inactive → no change.
    service._reconcile_queued_targets()
    assert service.store.target_get(tid)["state"] == "ready"

    # Active → queued.
    service.store.set_target_active(tid, active=True)
    service._reconcile_queued_targets()
    assert service.store.target_get(tid)["state"] == "queued"

    # Deactivated before dispatch → falls back to ready.
    service.store.set_target_active(tid, active=False)
    service._reconcile_queued_targets()
    assert service.store.target_get(tid)["state"] == "ready"


def test_queued_reconciliation_leaves_inflight_untouched(project_root: Path) -> None:
    """A mid-flight target carries no ready↔queued edge, so reconciliation is a
    no-op on it even while active."""
    service = _service(project_root)
    target = service.store.target_create(label="T", state="ready")
    tid = target["id"]
    service.store.set_target_active(tid, active=True)
    service._reconcile_queued_targets()
    assert service.advance_target_to_inflight(tid) is True
    assert service.store.target_get(tid)["state"] == "inflight"

    service._reconcile_queued_targets()
    assert service.store.target_get(tid)["state"] == "inflight"


def test_brief_creation_drives_ready_through_to_inflight(project_root: Path) -> None:
    """The dispatch producer advances a ready target to inflight even if
    get_status has not queued it this turn (ready → queued → inflight), and is a
    no-op once already queued."""
    service = _service(project_root)
    target = service.store.target_create(label="T", state="ready")  # ready
    tid = target["id"]

    assert service.advance_target_to_inflight(tid) is True
    assert service.store.target_get(tid)["state"] == "inflight"


def test_brief_creation_advances_an_already_queued_target(project_root: Path) -> None:
    service = _service(project_root)
    target = service.store.target_create(label="T", state="ready")
    tid = target["id"]
    service.store.set_target_active(tid, active=True)
    service._reconcile_queued_targets()
    assert service.store.target_get(tid)["state"] == "queued"

    assert service.advance_target_to_inflight(tid) is True
    assert service.store.target_get(tid)["state"] == "inflight"


def test_advance_on_an_already_inflight_target_writes_no_error_log(
    project_root: Path,
) -> None:
    """Re-briefing an inflight target is an ordinary no-op, not a failure.

    Both edges the producer tries are off-edge on an already-inflight target. A
    rolled-back write transaction logs ``store_write_failed`` at error level, so
    the edge has to be checked before the write rather than caught out of it.
    """
    service = _service(project_root)
    target = service.store.target_create(label="T", state="ready")
    tid = target["id"]
    assert service.advance_target_to_inflight(tid) is True

    assert service.advance_target_to_inflight(tid) is False
    assert service.store.target_get(tid)["state"] == "inflight"
    failures = [
        record
        for record in read_log_records(service.paths)
        if record["event"] == "store_write_failed"
    ]
    assert failures == []


def test_racing_transition_logs_no_error_row(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A target moved between the pre-check and the write is a benign no-op.

    The pre-check reads one connection and ``apply`` re-reads the row inside
    its own ``BEGIN IMMEDIATE``, so a concurrent dispatcher can land between
    them — the window the pre-check cannot close. The rolled-back write is
    recorded, but as the expected refusal it is, not at the error level a
    triage pass reads.
    """
    from openphysics.workflow.transitions import queued_to_inflight

    service = _service(project_root)
    target = service.store.target_create(label="T", state="ready")
    tid = target["id"]
    service.store.set_target_active(tid, active=True)
    service._reconcile_queued_targets()
    assert service.store.target_get(tid)["state"] == "queued"

    # The racing caller wins the row after the pre-check has read it, so the
    # pre-check passes on a state that no longer holds.
    real_target_get = service.store.target_get
    raced = False

    def racing_target_get(target_id: str, *args: object, **kwargs: object) -> dict:
        nonlocal raced
        row = real_target_get(target_id, *args, **kwargs)
        if not raced and target_id == tid:
            raced = True
            queued_to_inflight.apply(service.store, tid, actor="system")
        return row

    monkeypatch.setattr(service.store, "target_get", racing_target_get)
    assert (
        service._best_effort_transition(queued_to_inflight, tid, actor="system")
        is False
    )
    monkeypatch.undo()
    assert raced is True
    assert service.store.target_get(tid)["state"] == "inflight"

    records = read_log_records(service.paths)
    assert [record for record in records if record["level"] == "error"] == []
    rolled_back = [
        record for record in records if record["event"] == "store_write_rolled_back"
    ]
    assert len(rolled_back) == 1
    assert rolled_back[0]["level"] == "info"
    assert rolled_back[0]["context"]["exception_type"] == "InvalidTransition"


def test_advance_is_noop_on_non_dispatchable_target(project_root: Path) -> None:
    """A draft target is not a dispatch target; the producer leaves it as-is."""
    service = _service(project_root)
    target = service.store.target_create(label="T", state="ready")
    tid = target["id"]
    from openphysics.workflow.transitions import ready_to_draft
    ready_to_draft.apply(service.store, tid, actor="human")

    assert service.advance_target_to_inflight(tid) is False
    assert service.store.target_get(tid)["state"] == "draft"
