"""``GET /targets`` rows carry ``dispatch_in_motion``.

The dashboard decides whether a content edit must first stop a loop. The
store's gate decides that by an open current-revision brief, not by the
state, and the dashboard cannot see briefs — so the row says it.
"""

from __future__ import annotations

from pathlib import Path

from openphysics.service import BackendService
from openphysics.workflow.transitions import queued_to_inflight, ready_to_queued


def _service(project_root: Path) -> BackendService:
    service = BackendService(project_root)
    service.initialize_project()
    return service


def _inflight(service: BackendService, label: str) -> str:
    tid = service.store.target_create(label=label, deliverables=["a"], state="ready")["id"]
    ready_to_queued.apply(service.store, tid, actor="system")
    queued_to_inflight.apply(service.store, tid, actor="system")
    return tid


def test_rows_say_whether_an_open_brief_makes_the_dispatch_real(project_root: Path) -> None:
    service = _service(project_root)

    running = _inflight(service, "running")
    service.store.upsert_communication(
        kind="brief", role_set="calculator", target_id=running, revision=0,
        round=1, payload={"objective": "derive"},
    )

    reported = _inflight(service, "reported")
    brief = service.store.upsert_communication(
        kind="brief", role_set="calculator", target_id=reported, revision=0,
        round=1, payload={"objective": "derive"},
    )
    service.store.upsert_communication(
        kind="report", role_set="calculator", target_id=reported, revision=0,
        round=1, brief_id=brief["id"], payload={"summary": "done"},
    )

    idle = service.store.target_create(label="idle", deliverables=["a"], state="ready")["id"]

    rows = {row["label"]: row for row in service.daemon_call("list_targets")}
    assert rows["running"]["dispatch_in_motion"] is True
    assert rows["reported"]["dispatch_in_motion"] is False
    assert rows["idle"]["dispatch_in_motion"] is False
    assert {row["id"] for row in rows.values()} == {running, reported, idle}


def test_the_filters_still_apply(project_root: Path) -> None:
    service = _service(project_root)
    _inflight(service, "running")
    service.store.target_create(label="idle", deliverables=["a"], state="ready")

    labels = [row["label"] for row in service.daemon_call("list_targets", state="inflight")]
    assert labels == ["running"]
